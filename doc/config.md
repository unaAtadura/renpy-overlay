# 配置系统与设置窗口

对应源码：`src/renpy_overlay/config.py`（加载 / 校验 / 合并写盘）、`settings_window.py`（双栏设置窗口）、宿主热重载 `stream/host_core.py`（`reload_config` / `_apply_runtime_config`）。测试：`test_config.py`（首建默认值、非法 JSON / 类型错误逐项回退、坏文件不覆盖、各键默认/合法/缺失/越界、提示词键回退）、`test_settings_window.py`。

## 1. config.json 的位置与生命周期

`default_path()` 决定配置文件位置：

- **PyInstaller 打包后（frozen）**：固定 exe 所在目录（打包后配置跟随 exe，不受启动目录/快捷方式影响）；
- **源码运行**：以包文件位置反推项目根（`src/renpy_overlay/config.py` → 上两级，即 `pyproject.toml` 同级）——从任何工作目录启动都命中同一份配置；反推失败（如装进 site-packages）回退当前工作目录。

生命周期：文件缺失时 `_write_defaults` 写出全部默认键；读取失败 / JSON 非法 / 顶层非对象 → 回退 `AppConfig()` 默认值（**不回写用户的坏文件**，避免覆盖手工编辑）；字段级问题逐项回退默认值并记 WARNING。配置问题绝不导致程序崩溃。

## 2. 全部配置键（AppConfig 字段与校验规则）

校验辅助函数语义：`_read_bool`（非布尔回退）、`_read_str`（非字符串回退；`allow_empty=False` 时空串回退）、`_read_positive_int`（非整数或低于下限回退；**bool 是 int 子类不算合法数字**）、`_read_non_negative_int`、`_read_positive_float`、`_read_int_in_range`（越界回退）、`_read_percent`（1..100）、`_read_hotkey`（`parse_hotkey` 解析失败回退）。

### 翻译 / API

| 键 | 默认 | 下限/范围 | 说明 |
| --- | --- | --- | --- |
| `api_base_url` | `http://127.0.0.1:1234` | 非空 | OpenAI 兼容 API 地址（LM Studio / OpenAI / DeepSeek 等） |
| `api_timeout` | `30.0` | >0 | 请求超时秒数 |
| `model` | `""` | — | 空 = 自动 `GET /v1/models` 取第一个已加载模型 |
| `system_prompt` | 内置翻译提示词 | — | 可整个覆盖 |
| `api_key` | `""` | — | 非空时附 `Authorization: Bearer` |
| `api_base_url_chat` / `model_chat` / `api_key_chat` | `""` | — | AI 对话窗专用三键（仅对话窗口文本请求，紧随 `api_key`）；各自独立回退：基址空跟随主链路 `api_base_url`、模型空跟随主链路 `model`、密钥空跟随主链路 `api_key` |
| `enable_thinking` | `false` | — | 思考模式开关；关闭时三方言同发（见 [translation.md](translation.md) §1） |
| `reasoning_effort` | `"none"` | — | 关闭思考时的取值；置空不发送 |
| `api_base_url_vision` / `model_vision` / `api_key_vision` | `""` | — | 视觉三键；基址空跟随主链路、模型空自动发现（需 vision 能力）、密钥空不带鉴权头 |
| `api_base_url_asr` / `model_asr` / `api_key_asr` | `"https://dashscope.aliyuncs.com/compatible-mode/v1"` / `"qwen3-asr-flash"` / `""` | — | 非实时 ASR 三键；**基址/模型固定为 DashScope 默认值，缺键/空串回退，不再回退主链路**（主链路通常是纯文本模型，回退必然无法识别音频）；`api_key_asr` 留空回退主链路 `api_key`（入口提示非 DashScope Key 会 401）；仅支持 DashScope compatible-mode 端点 |
| `api_base_url_asr_rt` / `model_asr_rt` / `api_key_asr_rt` | `""` / `"qwen-audio-3.0-asr-flash-streaming"` / `""` | — | 实时 ASR 三键；基址/密钥**不回退其它链路，留空即不可用**；**模型固定为 `qwen-audio-3.0-asr-flash-streaming`**（缺键/空串回退，不建议修改） |

### 提示词与目标语言（默认简体中文）

| 键 | 默认 | 回退规则 | 说明 |
| --- | --- | --- | --- |
| `system_prompt` | 内置翻译提示词 | 非字符串回退默认；**空串合法**（不附加 system 消息） | 文本翻译 / 预构建 / 制作字幕共用的系统提示词；改为外文即得到该外文参考译文 |
| `screenshot_prompt` | `prompts.DEFAULT_SCREENSHOT_PROMPT` | 非字符串 / 空串 / 纯空白 → 默认（`allow_empty=False`） | 截图翻译首轮指令（手动与遥控两条链路共用） |
| `screenshot_retry_prompt` | `prompts.RETRY_SCREENSHOT_PROMPT` | 同上 | 译文疑似未翻译时的强化重试指令；仅 `screenshot_verify_translation=true` 时生效 |
| `screenshot_verify_translation` | `true` | 非布尔回退 `true` | 按 CJK 字符占比校验译文；**目标语言非中文时必须关闭**，否则每次截图都会多请求一次并记 WARNING |
| `subtitle_system_prompt` | `prompts.SUBTITLE_ZH_SYSTEM_PROMPT` | 非字符串 / 空串 / 纯空白 → 默认 | 一键字幕批量翻译系统提示词；**必须保留「编号\|译文」与「/」分行规则**，否则整批回退逐句 |
| `subtitle_max_line_chars` | `16` | 非整数 / <4 / >200 → `16` | 字幕每行最大字符数（协议超宽判定 + 分行兜底同用）；外文建议 32–42，需与提示词中的行宽规则一致 |

默认提示词常量集中定义在 `src/renpy_overlay/prompts.py`（零第三方依赖），`config.py` 以其作为默认值，升级后**不写新键时请求体与历史逐字节一致**。

**缓存口径**：文本翻译缓存（内存 + `translations.db` + 预构建）的键为 `hash(原文 + 提示词指纹)`；提示词等于内置默认时指纹为空串，哈希值与旧版完全一致（旧库继续命中）；自定义后新条目写新键、旧条目保留共存。截图链路的遥控器缓存（内存 + `screenshot.db` 签名缓存）不含提示词维度，故在提示词变化时按 `overlay_meta` 指纹清空重建（首次运行只记录不清空）。

### 自动翻译与缓存

| 键 | 默认 | 下限 | 说明 |
| --- | --- | --- | --- |
| `auto_translate` | `true` | — | 自动翻译开关（仅锁定状态生效） |
| `auto_translate_interval` | `1.0` | 0.1 | 轮询间隔秒 |
| `show_original_text` | `false` | — | 正文区是否随对话显示游戏原文（分支选项列表同样受其约束）。分支选项的译文在两种模式下均为「提问译文 + 编号选项译文」整段一次性呈现（提问与选项同范围，来自两级缓存/独立翻译，选项翻译目标与缓存键不变）；true 时额外先显示原文合并段，译文就绪后被整段替换 |
| `translation_cache_size_kb` | `512` | >0 | 内存缓存上限（KB） |

### 悬浮窗

| 键 | 默认 | 下限 | 说明 |
| --- | --- | --- | --- |
| `stream_window_width` / `stream_window_height` | `1000` / `200` | 240 / 80 | 正文窗尺寸（会被游戏窗口宽度钳制） |
| `stream_window_font_size` | `18` | 6 | 正文字号（像素） |
| `stream_window_line_spacing` | `1.15` | 1.0 | 行距倍数 |
| `stream_window_title_font_size` | `12` | 6 | 标题字号 |
| `stream_window_title_gap` | `2` | ≥0 | 标题窗与正文窗间距 |
| `translate_window_style` | `1` | 仅 1/2 | 悬浮窗样式（非法值回退 1） |
| `body_fill_color` | `"#FFFFFF"` | #RGB/#RRGGBB | 流式文字填充色（样式 1 的标题与正文；非法值回退默认；点设置窗口「确定」后即时生效） |
| `display_hold_seconds` | `1.2` | 0.0..10.0 | 上屏仲裁队列最短停留秒数：新 API 结果替换正文前至少保留的可读时间；0=几乎立即替换（仍受打字机/用户回看/世代号约束） |
| `choice_log_window_width` / `choice_log_window_height` | `150` / `300` | 100 / 150 | 选项副作用日志弹窗固定尺寸（见 [overlay-window.md](overlay-window.md) §8） |
| `chat_window_width` / `chat_window_height` | 同流式正文窗配置值 | 240 / 80 | AI 对话窗尺寸（键不存在或非法时**回退流式正文窗的配置值**） |
| `fullscreen_mode` | `"sdl"` | 仅 sdl/qt | 视频剪辑全屏渲染路径；非法值回退 **qt**（attach 保底） |
| `subtitle_system_prompt` / `subtitle_max_line_chars` | 见「提示词与目标语言」 | — | 一键字幕系统提示词与每行字符上限 |

### 截图 / 快捷键 / 遥控

| 键 | 默认 | 下限 | 说明 |
| --- | --- | --- | --- |
| `screenshot_compress_percent` | `10` | 1..100 | 截图发送 API 前等比压缩百分比 |
| `screenshot_api_concurrency` | `3` | 1..8 | 遥控批量与自动化多瞄准器每轮并发 vision 请求上限；1=恢复串行（既有行为），前台其他域不受此键影响 |
| `screenshot_prompt` / `screenshot_retry_prompt` / `screenshot_verify_translation` | 见「提示词与目标语言」 | — | 截图翻译指令、强化重试指令与译文校验开关 |
| `hotkey_main` | `"alt+t"` | 合法键位 | 快捷键模式主开关（不含 Ctrl 以规避 Ren'Py 持续快进） |
| `hotkey_window_1..12` | `"1".."8"` + 空串×4 | 合法键位或空 | 12 色截图窗口热键（红/红橙/橙/橙黄/黄/黄绿/绿/蓝绿/蓝/蓝紫/紫/紫红）；1-8 默认数字，9-12 默认空串=未绑定（空值不注册、不可触发、不报错） |
| `hotkey_mouse_escape` | `"alt+o"` | 合法键位 | 锁鼠标逃脱键 |
| `quick_menu_anchor_diameter` | `40` | 20 | 快捷菜单锚点圆形窗口直径（像素）；layout.json 记录的直径恢复时优先 |
| `remote_screenshot_enable` | `true` | — | 遥控截图 A/B 小圆窗开关 |
| `remote_screenshot_hide` | `true` | — | A/B 初始隐藏（true = 生成后保持隐藏，快捷菜单初始「显示遥控器」；此后以用户操作为准） |
| `remote_screenshot_diameterA` / `diameterB` | `50` | 20 | 触发器 / 瞄准器直径（像素） |
| `remote_screenshot_aimer_count` | `1` | 1..12 | 瞄准器（B）数量：各自装填不同截图区域（同区域先到先得），A 单击按区域创建序批量截图翻译并以色块汇总上屏；上限 = 可创建的截图区域窗口数（`MAX_SCREENSHOT_WINDOWS`）；构造期注入，改后需重启 |
| `remote_screenshot_interval` | `0.5` | 0.1 | 遥控器自动化周期截图间隔秒 |
| `remote_cache_size_count` | `50` | 1 | 自动化内存循环队列缓存条数 |
| `remote_cache_persist_enable` | `false` | — | 持久化缓存开关（默认关；开启后命中顺序内存 → 数据库 → API） |
| `remote_cache_db_size_count` | `40000` | 1 | 持久化缓存条数上限（冷端随机水位淘汰）。默认 `40000`；可手改任意 ≥1 整数（代码无硬上限，仅下限 1 校验与非法值回退）；仅 `remote_cache_persist_enable=true` 时写库生效；值过大时需权衡 `screenshot.db` 体积，以及每次写入的计数查询与超限淘汰采样带来的主线程扫描开销 |
| `remote_settle_frames` | `3` | 1 | 稳定窗口帧数（连续 N 帧相似才提交，过滤打字机逐字中间态；启动时读取） |
| `remote_signature_algo` | `1` | 仅 1/2 | 画面签名算法（1=精确哈希；2=感知签名；启动时读取，改后需重启） |
| `remote_auto_store_enable` | `false` | — | 自动化翻译成功后原图/缩略图是否写入 game_screenshot（默认不入库） |

配置文件中的键名为 `remote_screenshot_diameterA/B`（大写结尾），对应 `AppConfig.remote_screenshot_diameter_a/b` 字段。

`remote_cache_db_size_count` 的可配置性以代码为准：读取走 `_read_positive_int`，只有 `MIN_REMOTE_CACHE_DB_SIZE_COUNT = 1` 下限（类型错误或低于下限回退默认 `40000`），不存在 `MAX_*` 硬上限，因此手改 `config.json` 可设任意 ≥1 的整数。该键只在 `remote_cache_persist_enable=true` 时参与持久化缓存写入与超限淘汰；设置过大时，`screenshot.db` 体积、每次写入后的计数查询与超限淘汰采样都会增大主线程扫描开销，需自行权衡，工具不提供性能保证。

### 听歌识曲 / 预构建

| 键 | 默认 | 下限/范围 | 说明 |
| --- | --- | --- | --- |
| `recording_duration` | `8` | ≥3 | 录制系统音频时长秒 |
| `max_concurrency` | `4` | 1..64 | 预构建并发上限 |
| `initial_concurrency` | `1` | 1..64 | 起步并发 |
| `concurrency_increase_after` | `6` | 1..1000 | 连成功多少条并发 +1 |
| `latency_guard_seconds` | `15.0` | ≥1.0 | 时延闸门（中位时延超过则不升档） |
| `circuit_break_threshold` | `5` | 1..100 | 连续不可达熔断阈值 |
| `retries` | `2` | 0..10 | 单条普通失败重试次数 |
| `include_tl_strings` | `true` | — | 预构建是否扫描 game/tl/ |
| `tl_langs` | `[]` | 字符串列表 | tl 语言过滤（空 = 全部语言；非列表回退空） |
| `last_game_dir` | `""` | — | 预构建上次选择的游戏目录（自动记忆，无需手改） |

## 3. 合并写盘（update_config_keys）

供设置窗口 / 预构建窗口的单键变更落盘：读 raw → 只改 `updates` 中的键 → 整文件写回（`indent=2`，保留未展示键与手工编辑内容）。文件不存在或读取失败时以空骨架重建（仅写入 updates）；写盘失败记日志返回 False，不抛异常。

## 4. 双栏设置窗口（settings_window.py）

- 左侧功能栏目：翻译 / 预构建翻译缓存 / 视觉识图 / 语音识别 / 实时语音识别 / 截图翻译与快捷键 / 遥控截图 / 听歌识曲 / 视频录制与剪辑 / 流式窗口样式 / AI 对话窗；右侧为该栏目设置项；
- 项规格由 `SettingSpec` 描述，控件与类型匹配：布尔用开关、数值用范围步进框（范围与配置校验一致）、文本用输入框、系统提示词 / 截图指令 / 字幕提示词用多行文本、枚举（全屏渲染路径 / 悬浮窗样式）用下拉；
- **同一配置键可出现在多个栏目**（如主链路三键同属「翻译」与「预构建」），共用同一份 config.json；**切换栏目时重新读取配置文件**，同步在其他栏目所做的改动，避免互相覆盖；
- **改动即合并写盘**（`update_config_keys`），下次启动载入；
- 「确定」按钮触发**运行时热重载**（`host_core.reload_config` → `_apply_runtime_config`）：API 参数、自动翻译间隔、全局热键组、锁鼠标逃脱键等立即生效；提示词类键中，截图两键在下次截图请求时现取生效，字幕两键在下次任务生效，`system_prompt` 变更会同步切换翻译缓存指纹（内存立即清空，数据库旧条目保留）；已打开的剪辑窗口与预构建窗口也会经 `update_config` 替换配置引用（无需重开窗口；运行中的任务保持启动时快照）；无法安全热应用的键（悬浮窗样式与尺寸、对话窗尺寸、全屏渲染路径、内存缓存容量、遥控截图参数）不再单独标注——重载成功后统一弹「是否重启载入配置？」二次确认，选「重启」即以新配置重启程序（分离拉起新实例，注入模式自动重注入目标进程）、「不重启」关闭设置窗口、「取消」留在设置窗口（需求 future_自动重启.txt：确认后统一处理）；
- 重载失败（如热键被占用）时明确提示且运行时整体回退原配置，已写盘的新配置不受影响。

## 交叉链接

- 各键的消费方：翻译三链路 [translation.md](translation.md) / [screenshot.md](screenshot.md) / [asr.md](asr.md)；预构建并发 [pretranslate.md](pretranslate.md)；悬浮窗 [overlay-window.md](overlay-window.md)
- 请求体方言（enable_thinking / reasoning_effort）：[translation.md](translation.md) §1
