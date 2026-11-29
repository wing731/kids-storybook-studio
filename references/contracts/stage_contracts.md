# stage_contracts.md —— Stage 管线 JSON 字段速查表 + Gate 裁决契约

## flow-mcp 常驻守护健康检查命令

```bash
node -e "require('http').get('http://127.0.0.1:8787/api/health',r=>{let d='';r.on('data',c=>d+=c);r.on('end',()=>console.log(r.statusCode,d))}).on('error',e=>console.error('DOWN',e.code))"
netstat -ano | findstr :8787
```

## Stage 管线 JSON 字段速查表

| Stage | 唤醒成员 | 产物文件 | 关键字段（必填） | 门禁 |
|---|---|---|---|---|
| 0 | — | `series_bible.json` | `series_id/art_style/voice_bindings/compliance_blacklist` | — |
| 1 | 1号 | `storyboard.json` | `channel_recommendation/pacing_plan/shots[].spine_beat/shot_size/timing_master/t0_first_frame_onset/t1_motion_trajectory` | Gate 1 |
| 2A | 2号 | `style_lock.json` | `character_assets[].anchor_img_path/shot_visual_assets[].first_frame_path` | Gate 2A |
| 2B | 3号 | `audio_manifest.json` | `voice_bindings/audio_tracks[].vocal_duration_ms/locked_shot_duration_ms` | Gate 2B |
| 3 | 5号 | `animatic_reel.mp4` + `editorial_timeline.json` | `shots[].in_frame/out_frame/locked_frames` | Gate 2.5 |
| 4 | 4号 | `clip_manifest.json` | `clips[].clip_duration_ms/target_audio_duration_ms/max_credits` | Gate 3 |
| 5 | 5号 | `final.mp4` + `qa_report.md` | `audio_lufs/true_peak/delta_t_ms/字幕烧录次数` | Gate 4 |

## Gate 裁决标准 JSON 契约（`gate_verdict.json`）

```json
{
  "gate": "Gate_2A", "stage": 2,
  "verdict": "A_ACCEPT | REJECT_STRIKE_1 | CIRCUIT_BREAKER_HALT",
  "shot_id": "shot_03 | null", "retry_count": 0,
  "failing_checks": ["RGBA_ALPHA", "COLOR_SCRIPT_ARC"],
  "failing_fields": [{"key": "shot_visual_assets.0.first_frame_path", "expect": "1080x1920 RGBA", "actual": "768x1376 JPEG"}],
  "credits_impact": {"spent": 0, "remaining": 500},
  "decision_log_entry": {"ts": 1730000000, "stage": 2, "decision": "REJECT_STRIKE_1", "options_considered": ["redeploy", "halt_report"], "rejected_because": "no silent degrade"}
}
```

## `series_bible.json` 标准结构契约（Stage 0 必校验）

见同目录 `series_bible.schema.json`（唯一权威契约）。`voice_bindings` 含 `calibrated_speed` / `pitch∈[-6,+6]` / `vol=1` / `calibration_mode`（`locked_recipe`|`auto_target`）。

## decision_log 消费方与误拒绝监控（护栏对称性）

**decision_log 消费方**（避免只写不读的死数据）：
1. 团长每次发言的调度面板摘要最近 3 条决策；
2. Mode B 复盘逐条回放，统计三项指标：熔断率 / 误拒绝率 / 平均重做次数；
3. 交付时随 `qa_report.md` 一并归档，作为审计证据。

**误拒绝监控**（熔断的对称性——只拦「该拦的」不够，须防「该过的被误拦」）：
- 每次 `REJECT_STRIKE_1` / `CIRCUIT_BREAKER_HALT` 裁决后，若人类复核认定「判错」（合规产出被误拦），在 `decision_log.json` 记 `false_rejection: true` + `root_cause`（规则过严 / 机检器误报 / 契约理解偏差）。
- Mode B 汇总「误拒绝率 = false_rejection 次数 / 总拒绝次数」，累计超阈值即回改对应 Gate 参数或机检器阈值。
- 严禁只增不减地堆叠规则，导致护栏把合法请求拦掉、团队「永远不敢办事」。

## Gate 可执行参数公式速查

- **Gate 1 前置编译门禁**：`prompt_compiler.py --storyboard ... --bible ... --out 02_assets/compiled_prompts.json`；`check-compiled-prompts` 校验 md5 账实一致。
- **台词字数口径（Gate 1 裁决明确）**：每镜台词 8–14 字 = **纯汉字字符数（不含标点）**，与《单行无标点 ASS 字幕规范》的标点剥离口径一致。含标点计数会导致 shot 结尾标点误判越界。
- **Gate 2A**：高潮首帧 `central_spectacle_ratio <= 0.20`；角色立绘四角 `min(px) >= 250`。
- **Gate 2B**：`locked_frames = max(ceil((vocal_ms + head_pad_ms + tail_pad_ms) / 41.667), floor(visual_target_sec * 24))`；veo 镜 `locked_shot_duration_ms <= 7800`。
- **Gate 3**：`clip_duration_ms >= target_audio_duration_ms`；`FIRST_FRAME_DIVERGENCE_GUARD <= 2.2x`。
- **Gate 4**：`-16.0 ± 1.5 LUFS`；真峰值 `<= -1.0 dBTP`；`Δt = 0.000ms`（容差 ≤1 帧 41.7ms）。

## 运维三步（DSH 版）

1. `python studio_toolkit/studio_cli.py guard-expert-pack --pack .`（包内自检，零依赖）
2. 跑一次编译器自检：`python studio_toolkit/prompt_compiler.py --self-test`
3. DSH 环境无需 workbuddy 的注册/打包，skill 目录 bundle 直接放入 skill 根目录即可被加载。
