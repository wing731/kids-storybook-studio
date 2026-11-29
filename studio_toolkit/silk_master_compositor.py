#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""studio_toolkit / silk_master_compositor.py —— 【已废弃 shim，仅向后兼容】

================================================================================
v6.0 M6.2 收敛双合成器：本模块原 v3.2 策略已 100% 并入
`studio_compositor.py`（唯一标准母带合成引擎）。

本文件现为极简 shim：
  1. 打印废弃告警（stderr）；
  2. 将全部公开符号转发到 `studio_compositor.py`；
  3. 保证历史项目脚本 `from silk_master_compositor import ...` 不崩。

【严禁】再在本文件维护任何合成策略——所有策略单一权威源 = studio_compositor.py。
================================================================================
"""
from __future__ import annotations

import sys

# 转发全部公开符号（策略单一权威源 = studio_compositor.py）
from studio_compositor import (  # noqa: F401
    POLICY_VERSION,
    SOURCE_GENERATIVE,
    SOURCE_STATIC_PNG,
    FPS,
    F_OVERLAP,
    FADE_OUT_SEC,
    NIGHT,
    LOCKED,
    SEG_FRAMES,
    IN_FRAMES,
    OFFSET_FRAMES,
    OFFSET_SEC,
    ACC_TARGET,
    FINAL_FRAMES,
    FINAL_DURATION,
    XFADE_DUR,
    FRAME0_YAVG_GATE_MIN,
    FRAME0_YAVG_TARGET,
    BRIGHT_PASS_THRESHOLD,
    CRF,
    MAXRATE,
    BUFSIZE,
    FILE_SIZE_MIN_MB,
    FILE_SIZE_MAX_MB,
    FILE_SIZE_HARD_CAP_MB,
    CRF_CAP_VF,
    POST_ZOOM_TOKENS,
    HEAD_FADE_TOKENS,
    PolicyViolation,
    has_post_zoom,
    has_head_fade,
    assert_no_post_zoom,
    assert_head_full_bright,
    build_pass1a_vf,
    frame_budget_report,
    assert_gate4_frame0,
    assert_gate4_file_size,
)

__all__ = [n for n in globals() if not n.startswith("_")]

# 废弃告警（stderr，不干扰 stdout 数据流）
print(
    "[DEPRECATED] silk_master_compositor.py 已废弃，策略已并入 studio_compositor.py；"
    "请改用唯一标准母带合成引擎 studio_compositor.py。",
    file=sys.stderr,
)
