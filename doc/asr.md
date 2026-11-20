# 语音识别（非实时 / 实时）

对应源码：`src/renpy_overlay/video/asr.py`（非实时客户端）、`asr_rt.py`（实时客户端与开关控制器）、`asr_store.py`（asr.db）、`asr_history_window.py`（历史窗口）、`av_media.py`（音轨截取）、`clip/clip_asr.py`（剪辑单片识别任务）、`stream/text_logic.py`（实时上屏纯函数）、`stream/video_flow.py`（宿主接线）。测试：`test_video_asr.py`、`test_video_asr_rt.py`、`test_video_asr_store.py`、`test_video_asr_history.py`、`test_video_av_media.py`、`test_clip_asr.py`、`test_stream_window.py`（text_logic 部分）。

## 1. 非实时链路（asr.py）

OpenAI 兼容 `chat/completions` + `input_audio`（**qwen-omni 等全模态 chat 模型形态**，而非独立 `/audio/transcriptions` 端点）。主要使用场景：视频剪辑「制作字幕」（逐切片转写 + 翻译，见 [video.md](video.md)）与「语音识别」按钮（播放指针所在单片的 ASR + 翻译 + 落库）。

- **三键解析** `resolve_asr_options`：**基址/模型固定为 DashScope 默认值**（`DEFAULT_API_BASE_URL_ASR` = `https://dashscope.aliyuncs.com/compatible-mode/v1`，`DEFAULT_MODEL_ASR` = `qwen3-asr-flash`；config 缺键/空串回退），不再回退主链路 `api_base_url`/`model`——主链路通常是纯文本模型，回退必然无法识别音频；`api_key_asr` 空值仍回退主链路 `api_key`，入口经 `asr_api_key_fallback_hint` 提示 401 风险；
- **音频载荷** `audio_content`：wav 字节 → `input_audio` 段，`data` 必须用 **Data URL**（`data:audio/wav;base64,...`）而非纯 base64——DashScope compatible-mode 把 data 当音频 URL 解析，纯 base64 会被判 "The provided URL does not appear to be valid"（HTTP 400 实测）；
- **专用 ASR 模型形态** `is_dedicated_asr_model`：模型名含 "asr"（不区分大小写，如 qwen3-asr-flash / qwen-audio-3.x-asr-flash）时，只发**单条 user 消息且 content 仅含 input_audio 段**——text 指令段与思考方言字段会被其判 "The dedicated task `asr` does not support this input"（HTTP 400 实测）；通用全模态模型则按标准多模态形态附指令文本（`DEFAULT_INSTRUCTION`："请把这段音频中的语音内容逐字转写为文本……"）与 `temperature: 0`；
- **提示词固定**：转写指令为模块常量 `DEFAULT_INSTRUCTION`，**无配置键**（转写不锁定目标语言；专用 ASR 模型根本不发文本段）；可配置的是 ASR 三键（链路/模型/密钥）；
- **配置形态预检** `asr_http_config_hint`（纯函数）：请求前拦截 WebSocket 端点（`ws://`/`wss://`、`/api-ws/`）、DashScope 原生接口地址（`/api/v1/services/`）与仅支持实时/异步链路的模型名（`*-streaming`/`*-realtime`/`*-message`/`*-filetrans`），抛出可操作错误，不发起注定 HTTP 400 的请求；
- 音频来源：`av_media.extract_audio` 一次解码同时产出两种音频（送 API 与归档分离）：
  - **送 ASR**：`AudioResampler(s16, mono, 16kHz)` → 16k 单声道 s16 WAV，只在内存中使用，按 Data URL 发请求；
  - **归档**：保留源采样率/源声道布局，仅把样本格式转 **pcm_f32le** WAV（整数源按 /32768 归一化，f32 源直通）；不做降采样/下混/量化降位，识别成功后才写入 asr.db；
  - 兼容入口 `extract_wav` 仍只返回 ASR 规格（制作字幕/一键字幕用），不生成归档；
- 成功结果写入 asr.db（字幕制作场景**不落库**——落库的是剪辑窗口「语音识别」按钮的单片识别条目，见 [video.md](video.md) §4）；API 失败/超时/空结果一律不落库。

## 2. asr.db（asr_store.py）

```sql
CREATE TABLE IF NOT EXISTS asr (
    asr_id INTEGER PRIMARY KEY AUTOINCREMENT,
    audio BLOB NOT NULL,    -- 归档：源采样率/声道/pcm_f32le WAV（旧记录为 16k mono s16）
    text TEXT NOT NULL,     -- 语音识别文本
    duration INTEGER NOT NULL,  -- 音频时长（秒）
    translation TEXT NOT NULL DEFAULT ''  -- 译文（旧库升级后旧记录为空串）
)
```

新记录的 `audio` 是**解码后源规格 PCM 的 f32 WAV**（逐样本一致，不做降采样/下混/降位）；送 API 的 16k 单声道 s16 WAV 只存在于内存，不落库。旧记录仍可能是 16k 单声道 s16，播放/导出按 WAV 容器魔数兼容。

- **旧库兼容**：`CREATE TABLE IF NOT EXISTS` 不会补列；`open_store` 经
  `PRAGMA table_info(asr)` 探测 `translation` 缺失时执行
  `ALTER TABLE asr ADD COLUMN translation TEXT NOT NULL DEFAULT ''`，旧记录
  译文留空串，旧库不会导致打开失败或整体降级；
- `insert(audio, text, duration, translation="")`：译文可为空串；仍保持
  “空音频/空文本拒绝、运行时写失败短路降级”；
- `entries()` 不拉取 audio blob（列表只需时长/文本/译文，大字段按需经
  `audio(asr_id)` 单条读取，避免全表搬运），返回
  `(asr_id, duration, text, translation)`；
- 降级 / 主线程约束同全局口径；**实时识别结果从不调用本 store**（落库规避在宿主侧实现，见 §4）。

## 3. 语音识别历史窗口（asr_history_window.py）

自上而下：

1. **查找行**：输入框与上一个/下一个/删除/导出/全部导出按钮；部分文字匹配、不区分大小写（时长、语音文本与译文三列参与）并整行高亮，回车即向下查找；
2. **音量控制条**：拖拽/滚轮调节，所有播放条目共用同一音量，每次打开重置为**静音 0**；
3. **四列表格**：第一列播放/停止按钮（**同时只播一条**，切换先停前一条）；第二列音频时长（播放中每秒倒计时剩余时长，停止或播完恢复）；第三列语音文本；第四列译文。

支持逐条删除（同步删库、原位回选）、选中条目 Ctrl+C **同时复制原文与译文**（制表符分隔，译文为空时只复制原文；不复制时长/音频）。**导出**：把选中/全部记录的音频原始字节写入与 asr.db 同级的 `renpy_overlay_cache/asr/`（文件名 `<asr_id>.<ext>`，按 BLOB 魔数定扩展名，本库为 `.wav`，不转码不重编码）；重名一律跳过绝不覆盖，前台静默仅记日志；全部导出分片执行（每轮让出事件循环）且进行中禁用按钮防重入，完成汇总成功/跳过/失败计数。

**播放链路（与剪辑窗口对齐）**：`asr_audio_player.py` 优先把 asr.db 的 wav 经 FFmpeg `AudioResampler(s16/48kHz/stereo)` 转成与剪辑解码器相同的 PCM，再写入同款 `AudioRingBuffer` + `SdlAudioOutput`（1024 样本回调块、audioop 线性音量、系统默认 SDL 设备）；PyAV/SDL2 不可用或 SDL 设备打开失败时回退 Qt Multimedia。两窗口共用 `video/audio_params.py` 的 48kHz/stereo 参数与 0-100 → 0.0-1.0 线性音量曲线。播放启动日志记录实际采样率/声道/回调块/音量/驱动/设备，便于核对。**归档规格与残余差异**：新记录保存源采样率/声道/f32 WAV（解码后逐样本一致），旧记录仍为 16k 单声道 s16；播放端统一折叠到 48kHz/stereo s16，因此源为 >48kHz 或多声道时会在播放层受限，但归档本身保留原始规格。启动缓冲策略仍有差异：历史窗口把短片段整体预载后立即起播，剪辑引擎流式播放维持约 1.2s 水位；稳态听感不受影响。**体积影响**：f32 相对 s16 每样本 2 倍、立体声相对单声道 2 倍、48kHz 相对 16kHz 3 倍，最坏约 12 倍。

## 4. 实时链路（asr_rt.py）

移植自参考项目 `.reference_projects/asr_rt`，适配本项目的注入回调与后台缓冲
模式（feat/api-concurrency）。数据通路：

```
扬声器播放的声音 → soundcard WASAPI loopback 采集（100ms 分片）
                → 混缩单声道 + 重采样 16kHz PCM16（整数倍降采样 box filter，其余线性插值）
                → DashScope Recognition（经 OpenAI Realtime 事件语义转换层 OpenAICompatRealtimeASR）
                → 事件仅经 submit 回调入宿主队列，宿主写入 AsrRtContextBuffer（不上屏）
```

- **采集常量**：`CHUNK_MS = 100`（阻塞式 `record` 天然形成实时节奏）、`CAPTURE_SR = 48000`（按设备原生采样率采集避免内部重采样丢帧）、`TARGET_SR = 16000`、采集线程 join 超时 2s；
- **协议转换层** `OpenAICompatRealtimeASR`：请求映射 `connect → Recognition.start`、`append_input_audio → send_audio_frame`、`close → Recognition.stop`、`session_update` 声明 pcm16/16kHz 并构造识别实例；响应映射：中间增量（从句首累积的全量文本）→ `response.audio_transcript.delta`、句结束 → `conversation.item.input_audio_transcription.completed`、错误 → `error`。`dashscope.base_websocket_api_url` 由 `openai_base_url_to_ws_url` 转换（`https://{host}/compatible-mode/v1 → wss://{host}/api-ws/v1/inference`；已是 ws/wss 形态则原样用）；dashscope 延迟导入，依赖缺失时构造即抛 RuntimeError；
- **开关控制器** `AsrRtController`：构造注入 `submit`（事件入宿主队列）/ `notify`（标题窗提示）/ `is_busy`（保留兼容，不再使用）/ `acquire`+`release`（会话生命周期钩子，仅登记 `asr_rt` 域，不阻塞其他域）/ `options`（三键提供者）/ `on_state`（宿主重置后台缓冲）。`toggle`/`shutdown` 仅 Qt 主线程调用；
- **开启校验链**（任一失败回退为关并提示原因，**不占用会话域**）：缺 dashscope 依赖 → 基址/密钥任一为空（`api_base_url_asr_rt`/`api_key_asr_rt` **独立不回退其它链路，留空即不可用**；`model_asr_rt` 由固定默认值兜底）→ 无可用环回设备 → 连接失败；其他域在途不再阻止开启；
- **关闭**：立即停止（不等尾部 flush）并保留后台已转写内容，释放会话域钩子；
- **不落库/不上屏**：识别结果不入 asr.db、不写正文窗；定稿句与当前句写入 `video/asr_rt_context.py` 的 `AsrRtContextBuffer`（线程安全、默认保留最近 200 条、纯内存）；后续「汇总游戏信息」等后台任务可 `snapshot()`/`drain()` 读取；
- **保留的纯函数**：`stream/text_logic.py` 的 `compose_live_text` / `strip_asr_line_breaks` / `has_sentence_end` 仍作为可复用的文本编排工具（离线测试覆盖），实时链路不再调用；正文窗锚点不再随识别开关切换；
- **并发语义**：开启期间**不阻塞**翻译/截图翻译/非实时语音识别/听歌识曲/AI 对话/预构建；标题提示「实时语音识别中，识别结果转入后台」，关闭提示「实时语音识别已关闭」；
- AI 对话窗的「捕获」仍取正文窗当前内容；实时识别文本不在正文中，后续如需填入对话，应读取 `AsrRtContextBuffer` 快照（本次未接线）。

## 5. 配置要点

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `api_base_url_asr` / `model_asr` / `api_key_asr` | `"https://dashscope.aliyuncs.com/compatible-mode/v1"` / `"qwen3-asr-flash"` / `""` | 非实时三键；**基址/模型固定为 DashScope 默认值（缺键/空串回退，不再回退主链路）**；`api_key_asr` 空值回退主链路 `api_key`（入口提示非 DashScope Key 会 401）。ASR 仅支持阿里云 DashScope compatible-mode 端点；`*-streaming` / `*-realtime` / `*-message` / `*-filetrans` 等仅支持 WebSocket/异步，误填会被预检拦截（见下方排障） |
| `api_base_url_asr_rt` / `model_asr_rt` / `api_key_asr_rt` | `""` / `"qwen-audio-3.0-asr-flash-streaming"` / `""` | 实时三键；基址/密钥**不回退其它链路，留空即实时识别不可用**；**模型固定为 `qwen-audio-3.0-asr-flash-streaming`**（缺键/空串回退，不建议修改）；一键字幕同样复用这三键 |

**排障：HTTP 400「url error, please check url！」** 官方定义为模型与 API 端点不匹配。典型误配是把实时流式模型（如 `qwen-audio-3.0-asr-flash-streaming`）填入 `model_asr`，再由非实时 HTTP `chat/completions` 发出（实测 logs/renpy_overlay_20261119_224834.log）。修正：`model_asr` 改为 `qwen3-asr-flash`；`model_asr_rt` 保持实时流式模型不变；`api_base_url_asr` 保持 `.../compatible-mode/v1`（工作空间专属域名 `ws-{...}.maas.aliyuncs.com` 中的 `ws-` 是 WorkspaceId，不是 WebSocket）。剪辑「语音识别」与「制作字幕」入口均会在发请求前预检并在日志区域给出同一可操作提示。

## 交叉链接

- 音轨截取（16k wav）：[video.md](video.md)
- asr.db 汇总：[history-and-storage.md](history-and-storage.md)
- 并发模型与上屏仲裁：[architecture.md](architecture.md) §4
