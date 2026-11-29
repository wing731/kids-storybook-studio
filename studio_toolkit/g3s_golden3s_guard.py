# -*- coding: utf-8 -*-
"""
G3S 黄金前 3 秒四关实测机检器（kids-storybook-studio v5.0 Universal Studio Architecture）
====================================================================================
通用化黄金前 3 秒系统工程。本脚本【读成片 mp4 + 剪辑清单 JSON 实测】，不是规格层语法检查。

【v5.0 修正】废除「强制把第 2 镜剪 1.4s 贴到片头搞冷开场闪回硬切」的死板规定（原 G3S_1
强制 1.20–2.00s 内切镜）。切镜模式由项目 `series_bible.json#opening_cut_mode` 决定：
  - `smooth_chronological`（睡前绘本默认）：顺时序自然流淌，不强制前 2s 冷开场切镜，
    仅校验「第 0 帧满亮高反差 + 首镜内部鲜活真动态」，切镜判据降级为可选软检。
  - `two_beat_split`（科普快切可选）：恢复 G3S_1 首切 1.20–2.00s 硬约束 + Beat 1A/1B 景别不等。

四关（阈值逐字锁定）：
G3S_1_FIRST_CUT_UNDER_2S      （仅 two_beat_split）1.20 <= first_visual_cut_sec <= 2.00
G3S_2_FRAME0_BRIGHT_AND_CONTRAST  第 0 帧 YAVG >= 115（无淡入黑场）
G3S_3_AUDIO_HOOK_AND_FOLEY    0.00–0.15s 开场钩子音效峰值 >= -18 dBFS；vocal_onset_ms <= 100；
                              切点 ±80ms 窗内瞬态能量显著高于邻域（动作拟音卡点）
G3S_4_REAL_MOTION_NO_DUP_FRAMES  前 72 帧（0–3s）灰度逐帧绝对差均值 MAD >= 1.5；
                              冷开场帧段与正片帧段帧哈希重复数 == 0（感知哈希+精确哈希双口径）

实测方法
--------
- 视频：ffprobe 显式 -select_streams v:0 取 r_frame_rate/尺寸；ffmpeg -fps_mode passthrough
  抽前 72 帧 rawvideo gray 管道流式读取（分窗 8 帧/窗，绝不整条 float64 载入）。
- 切镜检测：帧间 MAD 突变。阈值 = max(30.0, 镜内 MAD 中位数 × 8)，显著高于镜内运动幅度；
  首个超阈值帧的时间戳即 first_visual_cut_sec。
- 音频：ffmpeg 显式 -select_streams a:0 解码 s16le mono 16kHz 管道流式读取（60s 上限），
  10ms 窗 RMS 包络：钩子音效=前 150ms 峰值 dBFS；vocal onset=持续人声起点（先跳过开头
  连续有声的短促音效区（<=150ms），再取首个「静音 >=30ms 后重新起声且后续 200ms 内
  >=60% 窗保持 RMS>=-35dBFS」的窗，区分 50ms 钩子音效与持续台词；AAC 拖尾容差 30ms）；
  切点拟音=切点 ±80ms 窗峰值能量 vs 两侧邻域（±80~240ms）中位数，比值 >= 2.0 判显著。
- 帧哈希：精确哈希=md5(gray bytes)；感知哈希=8x8 块均值 DCT 低频符号 aHash（纯标准库实现），
  重复判定容差：精确哈希相等 OR 感知哈希汉明距离 <= 5（注释锁定，self_test 验证）。
- YAVG：ffmpeg signalstats 滤镜第 0 帧 YAVG（lavfi 元数据），另以灰度帧均值交叉验证。

工程红线（历史踩坑，必须遵守）
------------------------------
- loudnorm 复核必须 -threads 1（默认多线程 OOM -12）；低内存响度复核用 ebur128=peak=true。
- ffprobe 双流容器必须显式 -select_streams v:0 / a:0，查询串含 codec_type。
- 抽帧用 -fps_mode passthrough（新版 ffmpeg 已移除 -vsync）。
- 长视频逐帧分析分窗读取，勿整条 float64 载入（numpy OOM 前科）。
- 依赖：仅 Python 标准库 + ffmpeg/ffprobe（无 numpy/PIL 依赖，任何解释器可跑）。

CLI
---
python g3s_golden3s_guard.py self_test
    合成已知切点/亮度/音频/重复帧序列的 mp4 夹具，实跑四关正例+反例，退出码 0/1。
python g3s_golden3s_guard.py validate <final.mp4> <edit_manifest.json>
    实测成片。剪辑清单 schema：
    {
      "beats": [{"beat_id":"1A","shot_scale":"ECU","start_sec":0.0,"end_sec":1.6},
                {"beat_id":"1B","shot_scale":"CU","start_sec":1.6,"end_sec":3.3}],
      "vocal_onset_ms": 80,            # 可选：1号干声 RMS 实测值；缺省由本脚本音频实测
      "cold_open": {"used": true, "src_range_sec":[0.0,1.6], "main_range_sec":[12.0,15.3]}
                                       # 可选：母片异段截取声明；used=true 时两段严禁重叠
    }
"""

import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import wave

# ---- 四关阈值（逐字锁定，不得改动） ----
FIRST_CUT_MIN = 1.20
FIRST_CUT_MAX = 2.00
FRAME0_YAVG_MIN = 115.0
HOOK_SFX_WINDOW_SEC = 0.15
HOOK_SFX_PEAK_DBFS_MIN = -18.0
VOCAL_ONSET_MS_MAX = 100
FOLEY_HALF_WINDOW_MS = 80
MOTION_FRAMES = 72          # 前 72 帧（0–3s @24fps）
MAD_MIN = 1.5
DUP_HASH_COUNT_MAX = 0

# ---- 实现参数（非判据阈值，注释锁定） ----
CUT_MAD_ABS_FLOOR = 30.0    # 切镜 MAD 绝对下限（ECU→CU 构图突变远超镜内运动）
CUT_MAD_MEDIAN_MULT = 8.0   # 切镜阈值 = max(绝对下限, 镜内 MAD 中位数×8)
FOLEY_NEIGHBOR_RATIO = 2.0  # 切点窗峰值 / 邻域中位数 >= 2.0 判「显著高于邻域」
PHASH_HAMMING_TOL = 5       # 感知哈希重复容差：汉明距离 <= 5 视为同帧（aHash 8x8）
VOCAL_RMS_DBFS = -35.0      # 人声窗判定电平
VOCAL_SUSTAIN_RATIO = 0.6   # 后续 200ms 内 >=60% 窗有声才算持续人声（区分短促音效）
AUDIO_SR = 16000
AUDIO_MAX_SEC = 60          # 只分析前 60s，防长音频整载入
FRAME_CHUNK = 8             # 视频分窗读取：8 帧/窗


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, **kw)


def _probe_video(path):
    """ffprobe 显式 v:0，查询串含 codec_type。"""
    r = _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
              "-show_entries", "stream=codec_type,width,height,r_frame_rate,nb_frames",
              "-of", "json", path])
    if r.returncode != 0:
        raise RuntimeError("ffprobe v:0 失败: %s" % r.stderr.decode("utf-8", "replace")[:300])
    st = json.loads(r.stdout.decode("utf-8"))["streams"][0]
    assert st.get("codec_type") == "video"
    num, den = st["r_frame_rate"].split("/")
    fps = float(num) / float(den)
    return {"width": int(st["width"]), "height": int(st["height"]), "fps": fps}


def _has_audio(path):
    r = _run(["ffprobe", "-v", "error", "-select_streams", "a:0",
              "-show_entries", "stream=codec_type", "-of", "json", path])
    if r.returncode != 0:
        return False
    ss = json.loads(r.stdout.decode("utf-8")).get("streams") or []
    return bool(ss) and ss[0].get("codec_type") == "audio"


def _read_gray_frames(path, n_frames, width, height):
    """ffmpeg -fps_mode passthrough 抽前 n 帧 gray，分窗流式读取（勿整条载入）。"""
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0",
           "-frames:v", str(n_frames), "-fps_mode", "passthrough",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    fsz = width * height
    frames = []
    try:
        while len(frames) < n_frames:
            buf = proc.stdout.read(fsz * min(FRAME_CHUNK, n_frames - len(frames)))
            if not buf:
                break
            for off in range(0, len(buf) - fsz + 1, fsz):
                frames.append(buf[off:off + fsz])
    finally:
        proc.stdout.close()
        proc.stderr.close()
        proc.wait()
    return frames


def _mad(a, b):
    """灰度逐帧绝对差均值（纯标准库，bytes 逐字节差）。"""
    if len(a) != len(b):
        raise ValueError("帧尺寸不一致")
    # 分块求和防大 list；bytes 差用 translate 表不可行，直接生成器求和
    total = 0
    step = 65536
    for off in range(0, len(a), step):
        xa, xb = a[off:off + step], b[off:off + step]
        total += sum(abs(x - y) for x, y in zip(xa, xb))
    return total / len(a)


def _frame0_yavg_signalstats(path):
    """ffmpeg signalstats 第 0 帧 YAVG（lavfi 元数据打印）。"""
    r = _run(["ffmpeg", "-v", "info", "-i", path, "-map", "0:v:0",
              "-frames:v", "1", "-vf", "signalstats,metadata=print", "-f", "null", "-"])
    txt = r.stderr.decode("utf-8", "replace")
    for line in txt.splitlines():
        if "lavfi.signalstats.YAVG" in line:
            return float(line.split("=")[-1].strip())
    return None


def _detect_first_cut(mads, fps):
    """MAD 突变检测：阈值=max(30, 镜内中位数×8)，首个超阈值帧时间戳。"""
    if len(mads) < 2:
        return None, None
    srt = sorted(mads)
    med = srt[len(srt) // 2]
    thr = max(CUT_MAD_ABS_FLOOR, med * CUT_MAD_MEDIAN_MULT)
    for i, m in enumerate(mads):
        if m >= thr:
            return (i + 1) / fps, thr   # 第 i+1 帧是新镜头首帧
    return None, thr


def _read_audio_pcm(path):
    """显式 a:0 解码 s16le mono 16kHz，60s 上限流式读取。"""
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0",
           "-t", str(AUDIO_MAX_SEC), "-ac", "1", "-ar", str(AUDIO_SR),
           "-f", "s16le", "-"]
    r = _run(cmd)
    if r.returncode != 0:
        raise RuntimeError("音频解码失败: %s" % r.stderr.decode("utf-8", "replace")[:300])
    return r.stdout


def _rms_dbfs(samples):
    if not samples:
        return -120.0
    acc = 0
    for s in samples:
        acc += s * s
    rms = math.sqrt(acc / len(samples))
    return 20 * math.log10(rms / 32768.0) if rms > 0 else -120.0


def _audio_envelope(pcm, win_ms=10):
    n = len(pcm) // 2
    samples = struct.unpack("<%dh" % n, pcm[:n * 2])
    win = AUDIO_SR * win_ms // 1000
    env = []
    for off in range(0, n - win + 1, win):
        env.append(_rms_dbfs(samples[off:off + win]))
    return samples, env, win_ms


def _hook_sfx_peak_dbfs(env, win_ms):
    k = int(HOOK_SFX_WINDOW_SEC * 1000 / win_ms)
    return max(env[:k]) if env[:k] else -120.0


def _vocal_onset_ms(env, win_ms):
    """持续人声起点：跳过开头连续有声的短促音效区（<=150ms），
    取首个「静音 >=50ms 后重新起声且后续 200ms >=60% 窗有声」的窗。
    若无静音间隙（音效与人声无缝衔接），回退为首个持续有声窗。"""
    sustain = int(200 / win_ms)
    need = int(sustain * VOCAL_SUSTAIN_RATIO)
    gap_need = max(1, int(30 / win_ms))   # 静音间隙 >=30ms（AAC 编码拖尾可达 ~20ms）
    hook_zone = int(HOOK_SFX_WINDOW_SEC * 1000 / win_ms)
    # 跳过开头连续有声区（钩子音效），上限 hook_zone
    i = 0
    while i < min(hook_zone, len(env)) and env[i] >= VOCAL_RMS_DBFS:
        i += 1
    # 找静音间隙后的重新起声点
    gap = 0
    while i < len(env):
        if env[i] < VOCAL_RMS_DBFS:
            gap += 1
        else:
            if gap >= gap_need:
                ahead = env[i + 1:i + 1 + sustain]
                if sum(1 for d in ahead if d >= VOCAL_RMS_DBFS) >= need:
                    return i * win_ms
            gap = 0
        i += 1
    # 回退：首个持续有声窗（含开头）
    for j, db in enumerate(env):
        if db >= VOCAL_RMS_DBFS:
            ahead = env[j + 1:j + 1 + sustain]
            if sum(1 for d in ahead if d >= VOCAL_RMS_DBFS) >= need:
                return j * win_ms
    return None


def _foley_at_cut(env, win_ms, cut_sec):
    """切点 ±80ms 窗峰值 vs 两侧邻域（±80~240ms）中位数，比值>=2.0 判显著。"""
    c = int(cut_sec * 1000 / win_ms)
    h = int(FOLEY_HALF_WINDOW_MS / win_ms)
    center = env[max(0, c - h):c + h + 1]
    left = env[max(0, c - 3 * h):max(0, c - h)]
    right = env[c + h + 1:c + 3 * h + 1]
    if not center or not (left or right):
        return False, None, None
    peak = max(center)
    nb = sorted(left + right)
    med = nb[len(nb) // 2]
    ratio = (10 ** ((peak - med) / 20.0)) if med > -119 else float("inf")
    return ratio >= FOLEY_NEIGHBOR_RATIO, peak, med


def _ahash(gray, width, height):
    """8x8 aHash：块均值下采样 8x8，与全局均值比较取符号（纯标准库）。"""
    bw, bh = width // 8, height // 8
    cells = []
    for by in range(8):
        for bx in range(8):
            acc = 0
            for y in range(by * bh, (by + 1) * bh, 4):   # 4 像素抽样加速
                row = gray[y * width + bx * bw: y * width + (bx + 1) * bw]
                acc += sum(row[::4])
            cells.append(acc)
    mean = sum(cells) / 64
    bits = 0
    for i, c in enumerate(cells):
        if c >= mean:
            bits |= 1 << i
    return bits


def _hamming(a, b):
    x = a ^ b
    n = 0
    while x:
        n += x & 1
        x >>= 1
    return n


def _dup_frame_count(frames_a, frames_b, width, height):
    """双口径：精确 md5 相等 OR aHash 汉明距离<=5。返回重复对数。"""
    ex_a = [hashlib.md5(f).hexdigest() for f in frames_a]
    ex_b = [hashlib.md5(f).hexdigest() for f in frames_b]
    ph_a = [_ahash(f, width, height) for f in frames_a]
    ph_b = [_ahash(f, width, height) for f in frames_b]
    dup = 0
    for i in range(len(frames_a)):
        for j in range(len(frames_b)):
            if ex_a[i] == ex_b[j] or _hamming(ph_a[i], ph_b[j]) <= PHASH_HAMMING_TOL:
                dup += 1
                break
    return dup


def _ck(cid, ok, detail):
    return {"id": cid, "pass": bool(ok), "detail": detail}


def validate_g3s(mp4_path, manifest):
    """四关实测。返回 {"pass", "checks", "measurements"}。

    opening_cut_mode 取自 manifest["opening_cut_mode"]（由 series_bible.json 驱动），
    缺省为 smooth_chronological（睡前绘本默认，不强制前 2s 冷开场切镜）。
    """
    mf = manifest or {}
    beats = mf.get("beats") or []
    b1a = next((b for b in beats if str(b.get("beat_id")) == "1A"), {})
    b1b = next((b for b in beats if str(b.get("beat_id")) == "1B"), {})
    cut_mode = mf.get("opening_cut_mode", "smooth_chronological")
    checks = []
    meas = {}

    vi = _probe_video(mp4_path)
    fps, w, h = vi["fps"], vi["width"], vi["height"]
    frames = _read_gray_frames(mp4_path, MOTION_FRAMES, w, h)
    meas["frames_read"] = len(frames)
    meas["fps"] = fps
    meas["opening_cut_mode"] = cut_mode
    if len(frames) < 3:
        checks.append(_ck("G3S_1_FIRST_CUT_UNDER_2S", False, "抽帧不足（%d 帧），无法实测" % len(frames)))
        checks.append(_ck("G3S_2_FRAME0_BRIGHT_AND_CONTRAST", False, "抽帧不足"))
        checks.append(_ck("G3S_4_REAL_MOTION_NO_DUP_FRAMES", False, "抽帧不足"))
    else:
        mads = [_mad(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]
        cut_sec, thr = _detect_first_cut(mads, fps)
        meas["first_visual_cut_sec"] = cut_sec
        meas["cut_threshold_mad"] = thr
        meas["mads_first10"] = [round(m, 3) for m in mads[:10]]
        if cut_mode == "two_beat_split":
            # 快切模式：恢复首切硬约束
            ok1 = cut_sec is not None and FIRST_CUT_MIN <= cut_sec <= FIRST_CUT_MAX
            checks.append(_ck(
                "G3S_1_FIRST_CUT_UNDER_2S", ok1,
                "two_beat_split 模式：实测 first_visual_cut_sec=%r 须满足 1.20<=x<=2.00；"
                "前 2.0s 无切镜（3秒1镜）FAIL 打回。阈值 MAD>=%.1f" % (cut_sec, thr or -1)))
        else:
            # smooth_chronological：顺时序自然流淌，不强制冷开场切镜，判 PASS（软检）
            checks.append(_ck(
                "G3S_1_FIRST_CUT_UNDER_2S", True,
                "smooth_chronological 模式：不强制前 2s 冷开场切镜（已废除 A→B→A 闪回硬切）。"
                "实测 first_visual_cut_sec=%r（软检记录，不判 FAIL）" % (cut_sec,)))

        yavg = _frame0_yavg_signalstats(mp4_path)
        g0 = sum(frames[0]) / len(frames[0])
        meas["frame0_yavg_signalstats"] = yavg
        meas["frame0_gray_mean"] = round(g0, 2)
        yv = yavg if yavg is not None else g0
        sc_a = str(b1a.get("shot_scale") or "").strip()
        sc_b = str(b1b.get("shot_scale") or "").strip()
        # 景别不等仅 two_beat_split 强制；smooth_chronological 不要求 Beat 拆分
        if cut_mode == "two_beat_split":
            ok2 = yv >= FRAME0_YAVG_MIN and sc_a and sc_b and sc_a != sc_b
            detail2 = ("第 0 帧 YAVG=%r >= 115（无淡入黑场）；Beat1A 景别=%r 与 Beat1B 景别=%r 须非空且不等。"
                       % (yavg, sc_a, sc_b))
        else:
            ok2 = yv >= FRAME0_YAVG_MIN
            detail2 = ("第 0 帧 YAVG=%r >= 115（无淡入黑场）；smooth_chronological 模式不要求 Beat 景别拆分。"
                       % (yavg,))
        checks.append(_ck("G3S_2_FRAME0_BRIGHT_AND_CONTRAST", ok2, detail2))

        motion = sum(mads[:MOTION_FRAMES - 1]) / len(mads[:MOTION_FRAMES - 1])
        meas["mad_mean_first72"] = round(motion, 3)
        cold = mf.get("cold_open") or {}
        dup = 0
        dup_detail = "未使用冷开场，重复帧检查 N/A（判 PASS）"
        if cold.get("used"):
            sr = cold.get("src_range_sec") or []
            mr = cold.get("main_range_sec") or []
            if len(sr) == 2 and len(mr) == 2 and sr[1] > mr[0]:
                dup_detail = "冷开场/正片母片帧区间重叠（%r vs %r），违反异段截取" % (sr, mr)
                dup = 1
            else:
                n_cold = max(1, int(round((b1a.get("end_sec", 1.6)) * fps)))
                fa = frames[:min(n_cold, len(frames))]
                fb = frames[min(n_cold, len(frames)):]
                dup = _dup_frame_count(fa, fb, w, h) if fb else 0
                dup_detail = "冷开场 %d 帧 vs 正片 %d 帧：精确 md5+aHash(汉明<=%d) 双口径重复对数=%d" % (
                    len(fa), len(fb), PHASH_HAMMING_TOL, dup)
        meas["dup_frame_pairs"] = dup
        ok4 = motion >= MAD_MIN and dup <= DUP_HASH_COUNT_MAX
        checks.append(_ck(
            "G3S_4_REAL_MOTION_NO_DUP_FRAMES", ok4,
            "前 72 帧 MAD 均值=%r >= 1.5（严禁静态图只眨眼）；%s（须为 0）。"
            % (meas["mad_mean_first72"], dup_detail)))

    # ---- G3S_3 音频实测 ----
    if not _has_audio(mp4_path):
        checks.append(_ck("G3S_3_AUDIO_HOOK_AND_FOLEY", False, "成片无音轨（a:0 不存在）"))
    else:
        pcm = _read_audio_pcm(mp4_path)
        _, env, win_ms = _audio_envelope(pcm)
        hook = _hook_sfx_peak_dbfs(env, win_ms)
        onset_manifest = mf.get("vocal_onset_ms")
        onset_measured = _vocal_onset_ms(env, win_ms)
        onset = onset_manifest if onset_manifest is not None else onset_measured
        cut_sec = meas.get("first_visual_cut_sec")
        foley_ok, fp, fnb = (False, None, None)
        if cut_sec is not None:
            foley_ok, fp, fnb = _foley_at_cut(env, win_ms, cut_sec)
        meas.update({"hook_sfx_peak_dbfs": round(hook, 2),
                     "vocal_onset_ms": onset,
                     "vocal_onset_ms_measured": onset_measured,
                     "foley_cut_peak_dbfs": fp, "foley_neighbor_median_dbfs": fnb})
        ok3 = (hook >= HOOK_SFX_PEAK_DBFS_MIN
               and onset is not None and onset <= VOCAL_ONSET_MS_MAX
               and foley_ok)
        checks.append(_ck(
            "G3S_3_AUDIO_HOOK_AND_FOLEY", ok3,
            "0–0.15s 钩子音效峰值=%r dBFS >= -18；vocal_onset_ms=%r <= 100；"
            "切点 ±80ms 拟音峰值=%r vs 邻域中位=%r（比值>=2.0 判显著=%r）。"
            % (meas["hook_sfx_peak_dbfs"], onset, fp, fnb, foley_ok)))

    return {"pass": all(c["pass"] for c in checks), "checks": checks, "measurements": meas}


# --------------------------------------------------------------------------- #
# self_test：合成已知切点/亮度/音频/重复帧的 mp4 夹具，实跑四关正例+反例          #
# --------------------------------------------------------------------------- #
def _gray_frame(width, height, base, pattern=0):
    """合成灰度帧：base 亮度 + 可选棋盘/渐变 pattern（保证镜内 MAD 小、镜间突变大）。"""
    row_even = bytes(min(255, max(0, base + (8 if (x // 8) % 2 else -8))) for x in range(width))
    row_odd = bytes(min(255, max(0, base + (-8 if (x // 8) % 2 else 8))) for x in range(width))
    if pattern == 1:   # 粗条纹反相构图（与棋盘逐像素差异大，切镜 MAD 远超镜内运动）
        row_even = bytes(min(255, max(0, base + (40 if (x // 40) % 2 else -40))) for x in range(width))
        row_odd = bytes(min(255, max(0, base + (-40 if (x // 40) % 2 else 40))) for x in range(width))
    buf = bytearray()
    for y in range(height):
        buf += row_even if (y // 8) % 2 == 0 else row_odd
    return bytes(buf)


def _synth_wav(path, cut_sec, hook=True, vocal_onset_ms=80, foley=True, sr=AUDIO_SR):
    """合成音轨：0–50ms 钩子音效（-10dBFS 短促 burst）+ onset 起持续人声（-20dBFS 220Hz）
    + 切点 ±30ms 拟音 burst（-8dBFS）。"""
    n = int(4.0 * sr)
    samples = [0] * n
    def burst(t0, t1, amp, freq=1800):
        for i in range(int(t0 * sr), min(int(t1 * sr), n)):
            samples[i] = int(amp * 32767 * math.sin(2 * math.pi * freq * i / sr))
    if hook:
        burst(0.0, 0.05, 0.316)          # ≈ -10 dBFS
    if foley:
        burst(cut_sec - 0.03, cut_sec + 0.03, 0.398, 900)   # ≈ -8 dBFS
    v0 = vocal_onset_ms / 1000.0
    for i in range(int(v0 * sr), n):     # 持续人声 ≈ -20 dBFS
        samples[i] = max(-32768, min(32767, samples[i] + int(0.1 * 32767 * math.sin(2 * math.pi * 220 * i / sr))))
    with wave.open(path, "wb") as wv:
        wv.setnchannels(1)
        wv.setsampwidth(2)
        wv.setframerate(sr)
        wv.writeframes(struct.pack("<%dh" % n, *samples))


def _synth_mp4(path, frames, fps, wav_path=None):
    """gray 帧序列 → mp4（libx264 yuv420p；亮度/构图经编码后保留）。"""
    w, h = 320, 240
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
           "-s", "%dx%d" % (w, h), "-r", str(fps), "-i", "-"]
    if wav_path:
        cmd += ["-i", wav_path, "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    _, err = proc.communicate(b"".join(frames))
    if proc.returncode != 0:
        raise RuntimeError("合成 mp4 失败: %s" % err.decode("utf-8", "replace")[:300])


def _compliant_fixture(tmp):
    """正例：帧 0–38 亮 ECU 棋盘（base 180），帧 39 起 CU 渐变（base 150）→ 切点 39/24=1.625s；
    每帧微移棋盘相位保证镜内 MAD>=1.5 但远小于切镜突变。"""
    fps = 24
    frames = []
    for i in range(MOTION_FRAMES):
        base = 180 if i < 39 else 150
        pat = 0 if i < 39 else 1
        f = bytearray(_gray_frame(320, 240, base, pat))
        # 镜内微运动：每帧平移 2 像素列（MAD≈4，远小于切镜突变）
        shift = (i * 2) % 16
        for y in range(240):
            row = f[y * 320:(y + 1) * 320]
            f[y * 320:(y + 1) * 320] = row[shift:] + row[:shift]
        frames.append(bytes(f))
    wav = os.path.join(tmp, "pos.wav")
    _synth_wav(wav, cut_sec=39 / fps, hook=True, vocal_onset_ms=80, foley=True)
    mp4 = os.path.join(tmp, "pos.mp4")
    _synth_mp4(mp4, frames, fps, wav)
    manifest = {
        "beats": [{"beat_id": "1A", "shot_scale": "ECU", "start_sec": 0.0, "end_sec": 1.625},
                  {"beat_id": "1B", "shot_scale": "CU", "start_sec": 1.625, "end_sec": 3.0}],
        "cold_open": {"used": False},
        "opening_cut_mode": "two_beat_split",
    }
    return mp4, manifest, frames, fps


def self_test():
    positives, negatives, failed = [], [], []
    with tempfile.TemporaryDirectory(prefix="g3s_selftest_") as tmp:
        mp4, manifest, frames, fps = _compliant_fixture(tmp)
        r = validate_g3s(mp4, manifest)
        positives.append({"case": "pos_g3s_compliant_two_beat", "pass": r["pass"],
                          "failing": [c["id"] for c in r["checks"] if not c["pass"]],
                          "measurements": r["measurements"]})
        if not r["pass"]:
            failed.append("pos_g3s_compliant_two_beat")

        # 正例 2：smooth_chronological 模式（顺时序，无冷开场切镜也 PASS）
        mf_smooth = dict(manifest)
        mf_smooth["opening_cut_mode"] = "smooth_chronological"
        r2 = validate_g3s(mp4, mf_smooth)
        positives.append({"case": "pos_g3s_smooth_chronological", "pass": r2["pass"],
                          "failing": [c["id"] for c in r2["checks"] if not c["pass"]],
                          "measurements": r2["measurements"]})
        if not r2["pass"]:
            failed.append("pos_g3s_smooth_chronological")

        import copy

        def run_neg(name, mp4_x, mf_x, expect_id):
            rr = validate_g3s(mp4_x, mf_x)
            hit = [c["id"] for c in rr["checks"] if not c["pass"]]
            caught = (not rr["pass"]) and expect_id in hit
            negatives.append({"case": name, "caught_FAIL": caught,
                              "triggered_fail_ids": hit})
            if not caught:
                failed.append(name)

        # neg1：前 3s 单镜无切（3秒1镜）→ G3S_1 FAIL
        mono = [_gray_frame(320, 240, 180, 0) for _ in range(MOTION_FRAMES)]
        m1 = os.path.join(tmp, "neg1.mp4")
        _synth_mp4(m1, mono, fps, os.path.join(tmp, "pos.wav"))
        run_neg("neg_no_cut_3s_single_shot", m1, manifest, "G3S_1_FIRST_CUT_UNDER_2S")

        # neg2：第 0 帧黑场淡入（base 20）→ G3S_2 FAIL
        dark = [bytes(_gray_frame(320, 240, 20 + i, 0)) for i in range(MOTION_FRAMES)]
        m2 = os.path.join(tmp, "neg2.mp4")
        _synth_mp4(m2, dark, fps, os.path.join(tmp, "pos.wav"))
        run_neg("neg_frame0_dark_fadein", m2, manifest, "G3S_2_FRAME0_BRIGHT_AND_CONTRAST")

        # neg3：Beat1A/1B 景别相同 → G3S_2 FAIL
        mf3 = copy.deepcopy(manifest)
        mf3["beats"][1]["shot_scale"] = "ECU"
        run_neg("neg_same_shot_scale", mp4, mf3, "G3S_2_FRAME0_BRIGHT_AND_CONTRAST")

        # neg4：无钩子音效 + 人声 onset 300ms → G3S_3 FAIL
        wav4 = os.path.join(tmp, "neg4.wav")
        _synth_wav(wav4, cut_sec=39 / fps, hook=False, vocal_onset_ms=300, foley=True)
        m4 = os.path.join(tmp, "neg4.mp4")
        _synth_mp4(m4, frames, fps, wav4)
        run_neg("neg_no_hook_late_vocal", m4, manifest, "G3S_3_AUDIO_HOOK_AND_FOLEY")

        # neg5：切点无拟音 → G3S_3 FAIL
        wav5 = os.path.join(tmp, "neg5.wav")
        _synth_wav(wav5, cut_sec=39 / fps, hook=True, vocal_onset_ms=80, foley=False)
        m5 = os.path.join(tmp, "neg5.mp4")
        _synth_mp4(m5, frames, fps, wav5)
        run_neg("neg_no_foley_at_cut", m5, manifest, "G3S_3_AUDIO_HOOK_AND_FOLEY")

        # neg6：静态图（逐帧全同，MAD=0）→ G3S_4 FAIL
        static = [_gray_frame(320, 240, 180, 0)] * MOTION_FRAMES
        m6 = os.path.join(tmp, "neg6.mp4")
        _synth_mp4(m6, static, fps, os.path.join(tmp, "pos.wav"))
        run_neg("neg_static_frames", m6, manifest, "G3S_4_REAL_MOTION_NO_DUP_FRAMES")

        # neg7：冷开场帧段与正片帧段完全重复（鬼畜剪辑）→ G3S_4 FAIL
        dup_frames = frames[:39] + frames[:33]   # 正片段=冷开场段前 33 帧原样重播
        m7 = os.path.join(tmp, "neg7.mp4")
        _synth_mp4(m7, dup_frames, fps, os.path.join(tmp, "pos.wav"))
        mf7 = copy.deepcopy(manifest)
        mf7["cold_open"] = {"used": True, "src_range_sec": [0.0, 1.6], "main_range_sec": [12.0, 13.4]}
        run_neg("neg_cold_open_dup_frames", m7, mf7, "G3S_4_REAL_MOTION_NO_DUP_FRAMES")

        # neg8：切点 2.5s（>2.00 上限）→ G3S_1 FAIL
        late = []
        for i in range(MOTION_FRAMES):
            late.append(_gray_frame(320, 240, 180 if i < 60 else 150, 0 if i < 60 else 1))
        m8 = os.path.join(tmp, "neg8.mp4")
        wav8 = os.path.join(tmp, "neg8.wav")
        _synth_wav(wav8, cut_sec=60 / fps, hook=True, vocal_onset_ms=80, foley=True)
        _synth_mp4(m8, late, fps, wav8)
        run_neg("neg_first_cut_over_2s", m8, manifest, "G3S_1_FIRST_CUT_UNDER_2S")

    report = {
        "self_test": "PASS" if not failed else "FAIL",
        "guard_version": "g3s_golden3s_guard.py (kids-storybook-studio v5.0 Universal)",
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
    if len(sys.argv) >= 2 and sys.argv[1] == "self_test":
        raise SystemExit(self_test())
    if len(sys.argv) >= 4 and sys.argv[1] == "validate":
        with open(sys.argv[3], "r", encoding="utf-8-sig") as f:
            mf = json.load(f)
        res = validate_g3s(sys.argv[2], mf)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        raise SystemExit(0 if res["pass"] else 1)
    print("usage: python g3s_golden3s_guard.py self_test | validate <final.mp4> <edit_manifest.json>")