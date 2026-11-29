# sprites/ · 真实水彩透明 PNG 精灵投放区

**当前状态（专家包出厂）：故意为空。**

产出方：**2号·苏美术** ｜ 消费方：**5号·郑合成** ｜ 法则：Watercolor Sprite Sheet Law

## 为什么这里是空的

本法则要求后期粒子的像素来自真实水彩原画（纸纹 / 晕染边 / 叶脉细节 / RGBA 真透明底）。
用代码画一张几何多边形或椭圆「假水彩」把目录填满，恰恰是本法则要根除的错误。
因此出厂包只交付规范、校验器、合成器与静态机检，**不交付伪造素材**。

`../manifest.json` 的 `pending_slots` 列出 7 个待产出槽位；每剧集开拍时由 2号 逐张产出。

## 投放规范

```
sprites/<category>/<sprite_id>.png
category ∈ { leaf, petal, feather, snow, mist, wind }
```

- 格式 **PNG / RGBA**，背景 alpha 恒 0，边缘为柔和晕染过渡；
  不得带白底 / 黑底 / 灰底 halo，不得有硬矩形边框。
- 必须具备真实水彩纸纹、湿纸晕染边与色料沉积、叶脉 / 花瓣脉 / 羽枝等手绘细节。
- 单张只放**一个**单体元素，四周留足柔边余量，便于 5号 做透视旋转与缩放。
- 严禁 `cv2.fillPoly` / `cv2.ellipse` / `ImageDraw.polygon` / SVG `<polygon>` 等几何图元
  描出的矢量剪影图标；严禁纯色填充或「糊边冒充晕染」。

## 投放后必须做

1. 计算 PNG 字节 md5。
2. 在 `../manifest.json` 的 `sprites[]` 追加一条完整 `sprite_meta_schema` 记录
   （`id / path / category / md5 / source / author / texture / alpha / human_review_verified / episode`）。
3. 将该槽位从 `pending_slots` 移除（append-only 留痕写在 `decision_log`）。
4. 在 `style_lock.json` 写 `vfx_sprite_refs: [...]` 与 `watercolor_sprite_sheet_verified: true`。
5. 5号 合成前跑 `load_sprite_sheet()` 与 `assert_real_watercolor_sprite()`；
   FAIL 即停合成上报 Gate 3，严禁降级用几何图元顶替。

## 快速自检

```bash
python -c "import sys; sys.path.insert(0,'..'); from watercolor_sprite_compositor import load_sprite_sheet; s=load_sprite_sheet('..'); print(s.ids())"
python ../geometric_silhouette_guard.py <本次合成脚本.py>
```
