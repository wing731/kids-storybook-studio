"""
================================================================================
studio_toolkit / first_frame_divergence_guard.py
kids-storybook-studio · v5.0 Universal · Gate 3 首帧结构偏离度机检断言
================================================================================

通用首帧结构偏离度机检（与项目无关）：

  【缺陷事实】机器 Gate 3 只验证「规格 / 逐帧 MAD / 第 0 帧亮度」，
  漏检了 Veo 3.1-Lite 在视频**中后段**凭空生成的贴纸爆炸与粗光带畸变：
  中后段帧出现粗大发光 S 形光带 + 密集扁平贴纸；
  或出现比主角大两倍的扁平异物。第 0 帧都很美，
  因此「首帧好看」不等于「整段可用」。

  【断言 `FIRST_FRAME_DIVERGENCE_GUARD`】
  对比生成视频 t=0% / 50% / 80% 三处的高亮暖色像素占比：
      若 max(ratio_50, ratio_80) / max(ratio_0, floor) > 2.2
      => 判定贴纸爆炸 / 光带畸变，Gate 3 FAIL。
  处置优先级（0 Flow 积分）：
      1) 先在该镜母片里滑动窗口选无伪影的干净帧段（剪掉悬空肢体伪影）；
      2) 全段畸变则回退采用 H3 已批准首帧的
         `oversampled_camera.py` 4K 超采样 lanczos 平滑运镜。

  【配套提示词铁律（写入 4号规则）】
  调用 Veo 3.1-Lite 时严禁要求「凭空大量生成 / 喷射新的飘落物或粗光带」
  （如 `releases a shower of...`），只驱动首帧中已绘出的角色、光影与微粒
  做自然柔和微动。

本模块只用 ffprobe/ffmpeg + Python 标准库，不依赖 numpy/PIL，0 Flow 积分。

用法：
    from first_frame_divergence_guard import first_frame_divergence_guard
    r = first_frame_divergence_guard("clips_live/shot_07.mp4")
    print(r["status"], r["max_ratio"])
================================================================================
"""
from __future__ import annotations
import json
import os
import subprocess

RULESET_VERSION = "3.3.0-perfect"
CHECK_CODE = "FIRST_FRAME_DIVERGENCE_GUARD"
RATIO_THRESHOLD = 2.2
RATIO_FLOOR = 0.002          # 除零保护：首帧占比下限
PROBE_W, PROBE_H = 96, 171   # 9:16 等比缩小，够表征色块占比
SAMPLE_POSITIONS = (0.0, 0.5, 0.8)
DEFAULT_FPS = 24


class DivergenceGuardViolation(RuntimeError):
    """违反 v3.3 Gate 3 首帧结构偏离度断言。"""


def _probe_frames(path: str) -> int:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=nb_frames,r_frame_rate", "-of", "json", path],
        capture_output=True, text=True, encoding="utf-8-sig", errors="replace")
    if r.returncode != 0:
        raise DivergenceGuardViolation("ffprobe 失败: %s" % (r.stderr or "")[:300])
    s = json.loads(r.stdout)["streams"][0]
    n = int(s.get("nb_frames") or 0)
    if n < 3:
        raise DivergenceGuardViolation("母片帧数 %d < 3，无法做结构偏离度检验" % n)
    try:
        num, den = s.get("r_frame_rate", "24/1").split("/")
        fps = float(num) / float(den or 1)
    except Exception:
        fps = DEFAULT_FPS
    return n, fps


def _warm_bright_ratio(path: str, frame_index: int, fps: float) -> float:
    """抽取单帧缩略 RGB，统计高亮暖色（金黄发光物）像素占比。"""
    t = (frame_index + 0.5) / fps
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-ss", "%.6f" % t,
         "-frames:v", "1", "-vf", "scale=%d:%d" % (PROBE_W, PROBE_H),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True)
    buf = r.stdout
    want = PROBE_W * PROBE_H * 3
    if len(buf) < want:
        raise DivergenceGuardViolation(
            "抽帧失败 frame=%d: 收到 %d/%d bytes（%s）" %
            (frame_index, len(buf), want, (r.stderr or b"").decode("utf-8", "replace")[:200]))
    hit, total = 0, PROBE_W * PROBE_H
    for i in range(0, want, 3):
        R, G, B = buf[i], buf[i + 1], buf[i + 2]
        # 金黄发光贴纸 / 粗光带：红绿高、蓝低、明显暖偏、整体偏亮
        if R > 150 and G > 110 and B < 160 and (R - B) > 40 and (R + G + B) > 360:
            hit += 1
    return hit / float(total)


def first_frame_divergence_guard(path: str,
                                 threshold: float = RATIO_THRESHOLD) -> dict:
    """Gate 3 断言主体：返回机读结果（不抛异常，由调用方决定 FAIL/PASS）。"""
    if not os.path.isfile(path):
        return {"check": CHECK_CODE, "status": "ERROR",
                "reason": "母片不存在: %s" % path}
    n, fps = _probe_frames(path)
    samples = []
    for pos in SAMPLE_POSITIONS:
        idx = min(n - 1, int(round(pos * (n - 1))))
        samples.append({
            "position": pos, "frame_index": idx,
            "warm_bright_ratio": round(_warm_bright_ratio(path, idx, fps), 6),
        })
    r0 = max(samples[0]["warm_bright_ratio"], RATIO_FLOOR)
    ratios = [s["warm_bright_ratio"] / r0 for s in samples[1:]]
    mx = max(ratios)
    failed = mx > threshold
    return {
        "check": CHECK_CODE,
        "ruleset": RULESET_VERSION,
        "status": "FAIL" if failed else "PASS",
        "path": path,
        "nb_frames": n,
        "fps": fps,
        "probe_size": "%dx%d" % (PROBE_W, PROBE_H),
        "threshold_ratio": threshold,
        "ratio_floor": RATIO_FLOOR,
        "samples": samples,
        "divergence_ratios": [round(x, 4) for x in ratios],
        "max_ratio": round(mx, 4),
        "verdict": ("贴纸爆炸 / 粗光带畸变：中后段高亮暖色占比相对首帧暴增 %.2f 倍 > %.1f"
                    % (mx, threshold)) if failed else
                   "中后段结构与首帧一致，无贴纸爆炸",
        "remediation": ("先滑动窗口选干净帧段；全段畸变则回退 "
                        "oversampled_camera 4K 超采样首帧推镜（0 积分）")
                       if failed else None,
    }


def assert_no_divergence(path: str, threshold: float = RATIO_THRESHOLD) -> dict:
    """硬断言版本：FAIL 直接抛异常。"""
    r = first_frame_divergence_guard(path, threshold)
    if r["status"] != "PASS":
        raise DivergenceGuardViolation("%s FAIL: %s" %
                                      (CHECK_CODE, r.get("verdict") or r.get("reason")))
    return r


if __name__ == "__main__":
    import sys
    paths = sys.argv[1:] or []
    print(json.dumps({
        "ruleset": RULESET_VERSION,
        "threshold": RATIO_THRESHOLD,
        "results": [first_frame_divergence_guard(p) for p in paths],
    }, ensure_ascii=False, indent=2))
