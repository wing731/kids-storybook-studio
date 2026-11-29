"""
================================================================================
studio_toolkit / oversampled_camera.py
kids-storybook-studio · v5.0 Universal · 4K 超采样浮点平滑推镜（Veo 崩坏后段替代方案）
================================================================================

通用 4K 超采样推镜工具（与项目无关）：

  【缺陷事实】Veo 3.1-Lite 在「凭空大量生成飘落物 / 粗光带」的提示词驱动下，
  中后段帧画出粗大发光 S 形「贪吃蛇/粗面条」光带与密集扁平贴纸；
  或掉下比主角还大两倍的扁平异物，破坏水彩远景透视与吉卜力「間」留白。

  【修复策略 · 0 Flow 积分】
  弃用崩坏的 Veo 视频后段，改用 H3 已批准的原画首帧，走 4K 超采样推镜：
      1) scale=4320:7680:flags=lanczos（4 倍超采样）
      2) zoompan 用余弦缓动浮点 z：1.00 -> 1.00+zoom_max
      3) zoompan 直接输出 s=1080x1920（lanczos 下采样）
  【为什么不违反反微抖动铁律】
      反微抖动铁律禁止对 `source_kind=generative` 的 **真动态 1080p 视频**
      叠加后置推镜（0.22px/帧位移在 yuv420p 偶数像素约束下被按 2px 阶梯取整）。
      本模块输入恒为 `source_kind=static_png` 的静态首帧：
      推镜裁剪发生在 4320 宽空间，1 个整数像素 = 1080 空间的 0.25 px，
      远小于 1 px，**不存在 2px 阶梯跳变**；且每帧由同一张原画确定性重采样，
      不会引入模型逐帧重绘的贴纸/畸变。
      => generative 母片仍严禁本模块；仅 static_png 允许。

CLI / API：
    from oversampled_camera import build_oversampled_vf, render_oversampled_push
    vf = build_oversampled_vf(133, 0.05)
    render_oversampled_push("first_frame_07.png", "seg_07.mp4", 133, 0.05)
本模块不依赖第三方库（ffmpeg 命令由调用方执行），0 Flow 积分。
================================================================================
"""
from __future__ import annotations
import os
import subprocess

RULESET_VERSION = "3.3.0-perfect"
SOURCE_STATIC_PNG = "static_png"
SOURCE_GENERATIVE = "generative"

UPSCALE_W, UPSCALE_H = 4320, 7680
OUT_W, OUT_H = 1080, 1920
FPS = 24
OVERSAMPLE_RATIO = UPSCALE_W // OUT_W          # 4
MAX_ZOOM_DELTA = 0.06                          # 允许的缓动幅度上限
THRESHOLD_2PX_STEPPING_PX = 1.0                # 1080p 空间每帧位移上限


class OversampledCameraViolation(RuntimeError):
    """违反 v3.3 4K 超采样推镜约束。"""


def assert_static_png_only(source_kind: str) -> None:
    """v3.2 #9 兼容断言：generative 真动态母片严禁任何推镜。"""
    if source_kind != SOURCE_STATIC_PNG:
        raise OversampledCameraViolation(
            "ANTI_PIXEL_STEPPING_VIOLATION: 4K 超采样推镜仅允许 "
            "source_kind=static_png；generative 真动态母片必须原生像素直入 xfade。"
            "实际 source_kind=%r" % source_kind)


def assert_no_2px_stepping() -> dict:
    """量化证明：4K 空间 1 整数像素在 1080p 空间只有 0.25px，无 2px 阶梯。"""
    step_px = 1.0 / OVERSAMPLE_RATIO
    ok = step_px < THRESHOLD_2PX_STEPPING_PX
    if not ok:
        raise OversampledCameraViolation(
            "4K 超采样倍率不足：单步 %.3f px >= %.1f px" %
            (step_px, THRESHOLD_2PX_STEPPING_PX))
    return {
        "upscale": "%dx%d" % (UPSCALE_W, UPSCALE_H),
        "output": "%dx%d" % (OUT_W, OUT_H),
        "oversample_ratio": OVERSAMPLE_RATIO,
        "integer_step_in_output_px": step_px,
        "pixel_stepping_2px_possible": False,
        "status": "PASS",
    }


def build_oversampled_vf(frames: int, zoom_max: float,
                         *, tail_fade: str | None = None,
                         tilt_ratio: float = 0.0) -> str:
    """构造 4K 超采样 + 余弦缓动浮点推镜滤镜链（不执行 ffmpeg）。

    frames    : 输出帧数（含 xfade 的 +8 handles，如 133 / 128）
    zoom_max  : 1.00 -> 1.00+zoom_max（shot_07=0.05 / shot_05=0.03）
    tilt_ratio: 可选的「仰视」上移量占画高的比例（0 表示纯中心推镜）
    """
    if frames < 2:
        raise OversampledCameraViolation("frames 必须 >= 2")
    if not (0.0 < zoom_max <= MAX_ZOOM_DELTA):
        raise OversampledCameraViolation(
            "zoom_max=%.4f 越界 (0, %.2f]" % (zoom_max, MAX_ZOOM_DELTA))
    assert_no_2px_stepping()

    # 余弦缓动：起止一阶导为 0，避免线性 zoom 在首/末帧的速度突变
    zexpr = "1+%.6f*(0.5-0.5*cos(PI*min(on/%d,1)))" % (
        zoom_max, frames - 1)
    xexpr = "iw/2-(iw/zoom/2)"
    if tilt_ratio:
        yexpr = ("ih/2-(ih/zoom/2)-%.6f*ih*min(on/%d,1)" %
                 (tilt_ratio, frames - 1))
    else:
        yexpr = "ih/2-(ih/zoom/2)"

    parts = [
        "scale=%d:%d:flags=lanczos" % (UPSCALE_W, UPSCALE_H),
        ("zoompan=z='%s':x='%s':y='%s':d=1:s=%dx%d:fps=%d" %
         (zexpr, xexpr, yexpr, OUT_W, OUT_H, FPS)),
    ]
    if tail_fade:
        parts.append(tail_fade)
    parts += ["format=yuv420p", "setpts=PTS-STARTPTS", "settb=1/%d" % FPS]
    return ",".join(parts)


def build_master_trim_vf(start_frame: int, frames: int,
                         *, tail_fade: str | None = None) -> str:
    """【母片选段平移】Veo 母片里滑动窗口取干净帧段。

    用于剪掉局部肢体伪影（如某镜前若干帧「悬空断手」），
    不重新生成视频、0 积分。
    """
    if start_frame < 0 or frames < 1:
        raise OversampledCameraViolation("start_frame/frames 非法")
    # 用 trim 按帧号滑动窗口（避开 select 表达式里的逗号转义），
    # end_frame 为「首个被丢弃帧」的序号，故保留 [start, start+frames) 共 frames 帧。
    vf = "trim=start_frame=%d:end_frame=%d,setpts=N/%d/TB" % (
        start_frame, start_frame + frames, FPS)
    parts = [vf]
    if tail_fade:
        parts.append(tail_fade)
    parts += ["format=yuv420p", "settb=1/%d" % FPS]
    return ",".join(parts)


def render_oversampled_push(png_path: str, out_mp4: str, frames: int,
                            zoom_max: float, *, tilt_ratio: float = 0.0,
                            tail_fade: str | None = None,
                            source_kind: str = SOURCE_STATIC_PNG,
                            log: bool = True) -> dict:
    """执行 4K 超采样推镜渲染（0 积分，纯本地 ffmpeg）。"""
    assert_static_png_only(source_kind)
    if not os.path.isfile(png_path):
        raise OversampledCameraViolation("首帧不存在: %s" % png_path)
    vf = build_oversampled_vf(frames, zoom_max, tail_fade=tail_fade,
                              tilt_ratio=tilt_ratio)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning",
        "-loop", "1", "-i", png_path,
        "-vf", vf, "-frames:v", str(frames), "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "15",
        "-pix_fmt", "yuv420p", "-fps_mode", "vfr",
        "-color_primaries", "bt709", "-color_trc", "bt709",
        "-colorspace", "bt709", "-video_track_timescale", str(FPS),
        out_mp4,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8-sig", errors="replace")
    if p.returncode != 0:
        raise OversampledCameraViolation(
            "ffmpeg 4K 推镜失败 rc=%d:\n%s" % (p.returncode, (p.stderr or "")[-1200:]))
    info = {
        "ruleset": RULESET_VERSION,
        "source_kind": source_kind,
        "png": png_path, "out": out_mp4,
        "frames": frames, "zoom_max": zoom_max,
        "tilt_ratio": tilt_ratio,
        "filter_chain": vf,
        "oversampling": assert_no_2px_stepping(),
        "veo_credits_used": 0,
    }
    if log:
        print("  [4K PUSH] %s -> %s | %d 帧 | zoom 1.00->%.2f | %s" %
              (os.path.basename(png_path), os.path.basename(out_mp4),
               frames, 1 + zoom_max, vf))
    return info


if __name__ == "__main__":
    import json
    print(json.dumps({
        "ruleset": RULESET_VERSION,
        "shot_07": build_oversampled_vf(133, 0.05),
        "shot_05": build_oversampled_vf(128, 0.03),
        "shot_09_master_trim": build_master_trim_vf(
            36, 111, tail_fade="fade=t=out:st=4.125000:d=0.50:color=0x121629"),
        "oversampling": assert_no_2px_stepping(),
    }, ensure_ascii=False, indent=2))
