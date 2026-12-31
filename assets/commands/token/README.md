# /token 统计图素材

- 底图（1920 × 1080 PNG）：`frame.png`（洛可可）、`Molili-frame.png`（Molili）、`ATRI-frame.png`（亚托莉系列复用至 `亚托莉`、`ATRI`、`ATRI_English`、`ATRI_heart`、`ATRI_simplify`、`ATRI_unstable`）、`Neuro-frame.png`（Neuro）、`玛丽（偶像）-frame.png`（玛丽·偶像）、`猫娘ATRI-frame.png`（猫娘ATRI，兼所有未单独定制人设的默认通用底图）、`小鸟游星野-frame.png`（小鸟游星野·泳装）、`言叶-frame.png`（言叶）、`洛灵-frame.png`（洛灵）、`千绘莉-frame.png`（千绘莉）。
- 透明立绘原图（RGBA PNG）：`洛可可.png`、`Molili.png`、`ATRI.png`、`Neuro.png`、`玛丽（偶像）.png`、`猫娘ATRI.png`、`小鸟游星野.png`、`言叶.png`、`洛灵.png`、`千绘莉.png`。Pillow 在每次查询时合成立绘、文字、表格和环图。
- `Xiaolai-Regular.ttf` 是小赖字体（Xiaolai SC Regular），授权见 [OFL.txt](OFL.txt)。

## 添加人设

将立绘与 1920 × 1080 底图 PNG 放入本目录，在 [主题表](../../../atribot/commands/bromidic/token_report/__init__.py) 中添加一项。键名与 `atribot/LLMchat/character_setting` 下的文件名一致，去掉 `.txt`。

- `portrait_box` 依次为立绘左上角 x、y 和显示宽高，衣服下沿对齐面板上沿 `y = 548`。
- `frame` 指定底图。`palette` 为前三个模型各设一组颜色，依次对应缓存命中、未命中输入、输出；「其它模型」固定为灰色。
- 尚未单独定制或未来新增的人设会自动回退使用 `猫娘ATRI` 默认主题，无需硬编码。
