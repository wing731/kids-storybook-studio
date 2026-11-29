# 真水彩透明精灵库 · Watercolor Sprite Sheet

> 归属：`studio_toolkit/vfx_sprites/` ｜ 产出方：**2号·苏美术** ｜ 消费方：**5号·郑合成**
> 适用：**全剧集、全镜头**。与童话自然主义天体美学守则并列生效、互不废止。

## 一、这条法则解决什么问题

睡前绘本动画的高光镜里，常需要在真动态水彩底片上叠加飘落的树叶、花瓣、羽毛、雪花，
以及柔和风带 / 朦胧银河星雾。历史做法是用 `cv2.fillPoly` / `ImageDraw.ellipse` 之类的
几何图元在代码里「画一片叶子」——结果粒子带着**规则多边形轮廓、纯色填充、等宽描边**，
与底层手绘水彩原画的纸纹、晕染、笔触完全不是一种材质，观众一眼看出是「贴上去的图标」。

**铁律**：粒子本体的像素必须来自**真实水彩透明 PNG 精灵图**，
后期只做变换与混合，绝不重绘轮廓，从而让特效与原画达到 100% 肌理统一。

| 禁止（旧路径） | 必须（唯一合法路径） |
|---|---|
| `cv2.fillPoly` / `cv2.polylines` / `cv2.ellipse` / `cv2.circle` 画叶片 | 加载 2号 交付的 RGBA 真实水彩 PNG |
| `PIL.ImageDraw.polygon` / `ellipse` / `regular_polygon` 画花瓣 | 三维透视旋转 + 景深缩放 + 逐片独立相位 |
| SVG `<polygon>` / `<ellipse>` / `<circle>` 规则轮廓 | 以精灵自身 alpha 做 screen / soft-light 混合 |
| 纯色填充 + 高斯模糊「糊一下」冒充水彩（糊边 ≠ 晕染边） | 高斯柔光只作**光晕层**，不充当粒子本体 |
| 用代码合成一张「看起来像水彩」的假精灵凑数 | 槽位留 `pending`，5号 停合成上报 Gate 3 |

**唯一豁免**：允许的细碎点状 bokeh 柔光晕可以继续用径向渐变 / 高斯模糊生成，
但只能作为**光晕层**，且代码行必须标注 `# sprite-law:allow-glow`；
不得用它画出叶片、花瓣、羽毛的形状。guard 只对该行豁免，Gate 3 仍需复核。

## 二、目录与命名

```
studio_toolkit/vfx_sprites/
├── README.md                          # 本文件：法则、规范、验收流程
├── manifest.json                      # 精灵清单 / 四指标 / md5 / 禁用图元唯一清单 / pending 槽位
├── watercolor_sprite_compositor.py    # 加载 + 四指标校验 + 透视旋转缩放 + 高斯柔光混合
├── geometric_silhouette_guard.py     # 静态扫描 5号 合成脚本，命中即 FAIL
└── sprites/
    ├── README.md                      # 投放规范（故意为空，见下）
    └── <category>/<sprite_id>.png    # 2号 按剧集投放的真实水彩透明 PNG
```

`category` 取值：`leaf` / `petal` / `feather` / `snow` / `mist` / `wind`。
`sprite_id` 用 snake_case，须与 `manifest.json` 的 `sprites[].id` 完全一致。

## 三、四指标硬验收（Real Watercolor Texture Contract）

每张 PNG 必须同时满足，缺一即由 `assert_real_watercolor_sprite()` 判 FAIL 退回 2号 重做：

1. **真实水彩纸纹** — 可见纤维 / 颗粒质感；不是纯色填充或均匀渐变。
   机检：不透明区亮度 `std >= 3.0`。
2. **晕染边缘** — 湿纸自然扩散的软边与色料沉积；不是锐利等宽描边 / 规则曲线。
   机检：柔边像素占比 `soft_edge_ratio >= 0.06`。
3. **细节纹理** — 叶脉 / 花瓣脉 / 羽枝等手绘细节，与本剧原画同笔触。
   机检：高频能量 `>= 1.0`。
4. **真透明底 + 柔和 alpha** — RGBA；背景 alpha 恒 0；无白 / 黑 / 灰底 halo；无硬矩形边框。
   机检：`mode == RGBA`、边框 alpha `<= 8`、不存在几乎全不透明的矩形轮廓。

阈值写在 `manifest.json` 的 `validation_thresholds`，是**下限而非审美结论**；
调整须经 Gate 3 裁决并 append-only 留痕，**人工亲审结论优先级更高**。

## 四、完整工作流

```
2号·苏美术
  ├─ 手绘扫描 / 图像生成 → 抠底 → 人工亲审四指标
  ├─ 投放 sprites/<category>/<sprite_id>.png
  └─ 在 manifest.json 的 sprites[] 登记 id/path/md5/source/texture/alpha/human_review_verified
        ↓
  style_lock.json 增列 vfx_sprite_refs + watercolor_sprite_sheet_verified: true
        ↓
5号·郑合成
  ├─ load_sprite_sheet() → 逐张 assert_real_watercolor_sprite()（FAIL 即停合成上报）
  ├─ composite_watercolor_sprite()：透视旋转 / 缩放 / 高斯柔光混合（只变换真实像素）
  ├─ geometric_silhouette_guard.py 扫描本次合成脚本，要求 verdict == PASS
  └─ qa_report.md 记录 sprite id + md5、guard 报告、局部放大目视复核结论
        ↓
Gate 3 / Gate 4
  └─ 抽放大局部帧：纸纹 / 晕染边 / 叶脉仍可见；无规则色块、无几何剪影 → 放行
```

若某类精灵未产出：2号 必须在 `style_lock.json` 显式写 `vfx_sprite_refs: []` 与
`sprite_pending: [...]`；5号 **停合成并上报 Gate 3**，严禁降级用几何图元顶替。

## 五、模块接口

```python
from watercolor_sprite_compositor import (
    load_sprite_sheet,                 # -> SpriteSheet（逐张校验，FAIL 抛 SpriteLawError）
    assert_real_watercolor_sprite,    # (meta, path, thresholds=None) -> (rgba np.ndarray, metrics)
    assert_no_geometric_silhouette,   # (source_code, filename) -> []；命中抛 GeometricSilhouetteError
    composite_watercolor_sprite,      # (frame_rgb, sprite, *, center, scale, angle_deg,
                                      #  tilt_deg, opacity, glow_radius, glow_strength,
                                      #  blend="screen") -> frame_rgb
)
from geometric_silhouette_guard import scan_paths   # (paths) -> report dict
```

`composite_watercolor_sprite()` 内含硬断言：**sprite 必须来自已校验的 SpriteSheet**，
不能把任意 np.ndarray 塞进来绕过四指标。

依赖：`numpy` + `Pillow`（`cv2` 非必需）。

## 六、静态机检

```bash
python geometric_silhouette_guard.py path/to/build_stage5.py path/to/other_vfx.py
```

- `verdict == PASS` → 退出码 `0`；`FAIL_GEOMETRIC_SILHOUETTE` → 退出码 `1`。
- 扫描 `.py` 文件；跳过 guard 自身与 compositor（它们内含禁令字符串字面量）、`__pycache__`。
- 以 `#` / `//` 开头的注释行不计；带 `# sprite-law:allow-glow` 的行按光晕豁免处理并记入报告。
- 禁用图元清单**唯一来源**是 `manifest.json` 的 `banned_geometric_primitives`，
  两份 py 模块运行时读取，避免口径漂移。

## 七、出厂诚实声明

本专家包出厂时 `sprites/` **故意为空**，`manifest.json` 的 `sprites: []` 且
`pending_slots` 列出 7 个待产出槽位。真实水彩透明 PNG 由 2号 按剧集产出后投放登记。

这是刻意设计：**用代码画一张几何假精灵把目录填满，本身就是这条法则要根除的错误**。
出厂包交付的是「法则 + 校验器 + 合成器 + 机检」，不是伪造的素材。
