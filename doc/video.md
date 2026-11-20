# 视频录制与剪辑

对应源码：`src/renpy_overlay/video/`（recorder / screen_capture / audio_capture / av_media）与 `video/clip/` 子包（剪辑窗口、SDL2 播放引擎、剪辑模型）；宿主入口 `stream/video_flow.py`。测试：`test_video_recorder.py`、`test_video_audio_capture.py`、`test_video_av_media.py`、`test_screen_capture.py`、`test_clip_*.py` 系列（18 个文件）、`test_one_click_subtitle.py`、`test_video_clip_flow.py`。

## 1. 视频录制（recorder.py / screen_capture.py / audio_capture.py）

快捷菜单「录制视频」开关式录制全屏（含系统音频），保存为 `renpy_overlay_cache/video/yyyyMMdd-hhmmss.mp4`（`default_video_dir`，目录不存在自动创建）。录制中菜单项显示「录制视频 mm:ss」；开始 / 每 10 分钟（`PROGRESS_INTERVAL_MS = 10*60*1000`）/ 结束提示走标题窗。录制不经 API、不占翻译/识曲互斥。

**双流方案**：

- **视频流**：PyAV（进程内 FFmpeg 库，pip 依赖自带动态库，无需自备 ffmpeg.exe）gdigrab 抓屏 + libx264 编码，统一录到 **mkv 中间容器**（`<时间戳>.tmp.mkv`）——无 moov 依赖、簇式容错封装：即使异常未 finalize，已写数据仍可被 remux；
- **音频流**：`audio_capture.record_loopback` 后台线程持续环回录音到临时 wav（三重回退与识曲同源，可用性标志直接复用识曲模块单一事实来源；区别在时长语义——持续录制直到 stop_event 置位，wav 边录边写、停止后 `wave.close` 补全 RIFF 头）；无可用录音方案时降级仅视频。

**编码参数**（`screen_capture.record_screen`，daemon 线程）：gdigrab options `framerate/offset_x/offset_y/video_size`（**物理像素几何**——`physical_geometry` 把 Qt 逻辑像素乘 `devicePixelRatio` 换算，DPR≠1 屏幕上直接用逻辑值会只录到左上一块）；编码器 `libx264`、`pix_fmt yuv420p`、`preset ultrafast`、fps `DEFAULT_RECORD_FPS = 30`；**尺寸必须显式设置**（PyAV 19 的 `add_stream` 预置 640x480 且不随输入帧更新）。逐帧检查 stop_event——协作式停止，置位后 ≤1 帧间隔退出并正常 finalize。

**停止状态机**（`VideoRecorder`，Qt 主线程 + 信号）：`_recording/_stopping` 双标志防重入；停止顺序固定：置停止事件 → 编码线程 `_capture_done` 信号（queued 回主线程）→ stop_event 停录音并 join（等 wav 头写完）→ `merge_streams` 封装 → 清理临时文件 → 提示结束。编码线程意外退出或失败按**中止收尾**（不保留产物）。封装失败回退：mkv 中间文件改名为 `.mkv` 最终产物（不丢录像）。

**双流合并**（`av_media.merge_streams`）：视频流 packet copy（`add_stream_from_template`）+ aac 音轨 → mp4；仅视频时退化为单流 remux（mkv → mp4，秒级）。关键细节：

- **时间戳归零**：gdigrab 用系统启动起的墙钟 pts，与音频流（零起点）不同空间，交错 mux 会 EINVAL——首个视频包 pts 记为基点后逐包平移到零；
- **`-shortest` 语义**：mkv 容器级 duration 不可靠，逐包累计视频终点时长，音频解码到 `frame.time >= video_end_s` 截断（截短不补齐）；
- **aac 布局归一化** `_native_layout`：wav 读回的布局常为非命名形式（`'2 channels'`），FFmpeg 8 系编码器只接受 native 命名布局（否则 `avcodec_open2` 返回 EINVAL）——按声道数映射 mono/stereo/5.1 等；音频流须在首个包 mux 前添加并配置（含显式 `time_base`，否则 mux rebase 遇 0/1 时基报错）。

`av_available()`：惰性 import 探测 PyAV（结果进程内缓存）；PyAV 不可用时录制降级提示、字幕制作/剪辑不可用，不影响其它功能。

## 2. 剪辑主窗口（clip/editor_window.py）

快捷菜单「视频剪辑」打开。三区布局：**资源窗口 | 视频播放器 | 日志窗口**；下部快捷按钮行（分割/删除/合并/退回/标记切片/上一帧/下一帧/制作字幕/一键字幕/加载字幕/**语音识别**/应用）→ 时间轴 → 声波图。

- **资源面板**（resource_panel.py）：导入视频/文件夹（双击载入，默认打开 video 目录）、排序；
- **日志区域**（log_panel.py）：内部进度通道——导出/字幕/载入等任务进度与状态**显式上报**（区别于 root logger 桥接的诊断通道），默认简洁模式恒可见、切换显示等级不丢失；「调试」按钮切换 DEBUG 诊断通道显示（root logger 桥接）；
- **快捷键**（窗口激活时生效，见 §4 内存时序）：space 暂停/播放、←/→ 步退/步进 1 秒、Ctrl+←/→ 步进 1 帧（均支持长按 2 秒后 0.5 秒间隔连发）、x 分割 / Del 删除 / c 合并 / Ctrl+z 退回 / f 标记切片（选中声波图才生效的分割/删除除外）；
- **时间轴**（timeline_view.py）与**声波图**（waveform_view.py）可缩放、点击 seek；声波图支持切片蒙版预览（点击蒙版跳到切片起点播放至终点自动暂停）与片段拖拽重排；共用视图状态 `view_state.py`（缩放/窗口）；波形数据由 `waveform.py` 提取并落 **sidecar 缓存**；声波图绘制按可视窗口裁剪（整段逐列绘制会因 GIL 饥饿实时线程）；
- **全屏字幕**（subtitle_overlay.py）：进入全屏时按当前视频自动查找**同目录同名 ASS**（`X.mp4` → `X.ass`）加载并立即显示，无需手动操作；每次进入全屏都重新查找（换视频后命中新字幕）；文件不存在/读取失败/空条目**静默降级**（仅 logger 一条提示，不弹窗、不阻塞全屏）；同步方式：引擎 `position_changed` 每上屏一帧驱动 `entry_at` 按 `start_ms <= ms < end_ms` 命中——播放、暂停、拖动进度条、步退/步进、长按连发 seek 后字幕与画面一致；底部悬浮控制条显示时字幕上移让位（92px）、隐藏后回落；退出全屏清理字幕数据，嵌入播放无残留。

## 3. SDL2 播放引擎（clip/player/）

- `engine.py` 编排 + `decoder.py`（PyAV 解码）+ `queues.py`（双缓冲包/帧队列）+ `audio_output.py`（SDL2 音频输出）+ `renderer_sdl2.py`（SDL2 视频渲染）+ `sync_clock.py`（**音频主时钟**）+ `keyframe_index.py`（关键帧索引）+ `source_filter.py`（流选择）+ `stats.py`；
- **音频输出参数统一**（`video/audio_params.py`）：解码重采样与 SDL 设备均为 **s16 / 48kHz / stereo**，音量 0-100 → 0.0-1.0 线性曲线；语音识别历史窗口复用同一 `AudioRingBuffer` + `SdlAudioOutput` 链路（`video/asr_audio_player.py`）。归档音频本身为源规格 f32 WAV；>48kHz 或多声道源在播放层折叠到 48kHz/stereo。
- 特性：异步 seek **合并节流**（连续拖拽不花屏不卡死）、关键帧索引加速定位、音频主时钟驱动同步；`probe.py` 轻量探测媒体元数据（不启引擎）；
- **全屏**（fullscreen_player.py）：「全屏」按钮进入 SDL 独立顶层窗口（`fullscreen_mode: "sdl"`，默认；Esc 退出，悬浮面板控制播放）；`"qt"` 为 Qt 顶层画布重绑保底回退路径（存在窗口不显示风险，故非默认；非法值回退 qt）。**两条全屏路径均叠加 ASS 字幕**（subtitle_overlay.py）：SDL 路径由主线程 Qt 光栅化文字为不可变 RGBA8888 快照，渲染线程在 `_upload_and_present` 内（仅全屏态）惰性创建 ABGR8888 纹理 RenderCopy 叠加——SDL 对象仍全部限定渲染线程，仅快照跨线程只读传递；`request_repaint` 供暂停态控制条让位/快照更新时重上屏最后一帧；叠加失败一次性降级为无字幕（不影响播放与音频时钟）；attach 路径由画布上的 Qt 原生子控件标签自绘（鼠标穿透不挡控制条唤醒）。

## 4. 剪辑模型（clip/editing/）

- `model.py`：时间轴 / 切片标记数据模型；`clip_marker.py`：f 键切片标记（**重叠分步时序**：一次按键只做一步变更）；`commands.py`：命令流（Ctrl+z 退回、c 合并、Del 删除）；
- `exporter.py`：**导出两模式**——重编码（帧精确，CRF 可调默认 18）或关键帧吸附（无损流拷贝，边界对齐关键帧）；导出前**预估大小**（三级回退估算）、可中断（`_ExportWorker` QThread，半成品自动清理）；
- `subtitle.py`：「制作字幕」逐切片截取音轨转 16k wav（`av_media.extract_wav`）发 ASR 模型转写 + **按 `system_prompt` 翻译（默认中文）**，生成**双语 ASS 字幕**（目标语言第一行 / 原文第二行，与视频同名）；制作期间占用 API 互斥槽（与实时语音识别同模式阻塞其余请求）；再次点击停止并保留已落盘内容；「加载字幕」解析同名 ASS 映射为切片标记；**全屏叠加显示**（`../subtitle_overlay.py`）是独立的显示用途——只读复用 `parse_ass`/`SubtitleEntry` 做全屏画面叠加（见 §2/§3），不改切片/时间轴数据，与「加载字幕」互不替代、互不干扰；
- `clip_asr.py`（**「语音识别」按钮**，位于「加载字幕」之后）：取波形图播放指针所在切片（左闭右开 `start <= ms < end`）→ `av_media.extract_audio` 一次解码同时得到 **送 ASR 的 16k 单声道 s16 WAV** 与 **归档用源采样率/声道/pcm_f32le WAV** → `model_asr` 对应模型（ASR 三键经回退链解析）转写 → 主链路 `model` 按 `system_prompt` 翻译 → **仅当识别+翻译成功后，把归档 f32 WAV** 与原文/译文写入 `asr.db`（送 ASR 的 16k wav 只在内存中使用；API 失败/空结果不落库；归档生成失败也不落库）。`duration` 取切片时长换算为秒（四舍五入且至少 1 秒）；无切片标记时按钮置灰，指针不在任何切片内时仅日志提示（不请求、不落库、不弹窗）；入口先经 `asr_http_config_hint` 预检，流式模型/WS 端点等 HTTP 不兼容配置直接日志提示且不启动后台任务；期间占用 API 互斥槽，后台 QThread 执行、进度与结果写日志区域 category=「语音识别」，asr.db 仅在 Qt 主线程写入（宿主注入 store；None 时只输出不入库）；
- `one_click_subtitle.py`（独立模块，删除模块 + 按钮接线即可整体移除）：**「一键字幕」整段视频直接生成双语 ASS，无需人工切片**——整段音轨 `extract_wav` → DashScope `Recognition` 流式喂入实时 ASR 三键（`model_asr_rt`，fun-asr realtime 系；句末事件自带毫秒时间戳；dashscope 延迟导入，缺失降级提示）→ **分组批量翻译**（约 10 句/次「编号|译文」协议 +「/」分行标记；协议失败自动回退逐句）→ 中文编排 → 双语 ASS 逐批追加落盘（头段一次 + flush，中断保留已写内容）；入口在「制作字幕」与「加载字幕」之间，交互同制作字幕（二次确认、进行中再点停止、日志区域实时进度 category="字幕"、期间占用 API 互斥槽）。**进度提示与停止语义**：音轨以约 5 倍速节奏喂入（流式 LLM-ASR 按实时量级供给防服务端积压；一次性泵入长音频会使收尾 stop() 阻塞等服务端转写全部积压）；ASR 全程心跳间隔 ≤4.5s——喂入中报「已送/总秒数、已识别句数、已用时」，送完后报「等待识别服务返回」状态（与无进展区分）；停止请求在喂入分片间隔或收尾轮询（1s）内响应（≤2s），SDK 收尾转后台守护线程自行完成。**两阶段流程与识别缓存**：阶段一（识别）把句子级结果逐条追加写入同目录缓存 `X.ass.cache`（JSON Lines：meta 行（视频路径/音轨时长/模型名）+ sentence 行（begin/end/text，绝对时间戳）+ status 行（complete=识别完成 / ass_done=字幕已从完整缓存生成），每条追加后立即 flush，进程中断零丢失；损坏行跳过并记 warning）；阶段二（编排）在识别完成后统一读缓存 → 分行 → 原文对齐 → 分组批量翻译 → ASS **完整重建**（头段 + 全部条目；识别缓存完整时随时可从缓存重放，自愈编排中断的半成品）。**中断与续做语义**：识别阶段中断 → 只保留缓存（已识别 N 句全部留存），**不创建/不修改 ASS**，日志输出「已中断（识别阶段），缓存已保留 N 句，可从 mm:ss 续做」；编排阶段中断 → 缓存已完整保留，再次点击跳过识别直接从缓存重放生成；缓存 status=ass_done 且 ASS 仍在 → 提示已完成并返回。**断点续做与去重**：缓存 partial 时从最大结束时间**向前回溯 3 秒**（`RESUME_OVERLAP_S`，流式 ASR 从句中起喂会漏句首音节）重识别，新句平移到绝对时间轴并丢弃 `end ≤ 续做起点` 的重叠句（句末时间对齐去重，不引入文本相似度匹配）后追加进缓存，阶段二从缓存全集重放；缓存不存在而 ASS 有条目时按 ASS 末尾兜底续做（`read_resume_point`，兼容旧产物）。**元数据校验**：缓存 meta 与本轮视频路径/音轨时长/模型名比对——时长差 >5s 视为不同视频，旧缓存改名 `.ass.cache.bak` 保全后从头识别（改名失败中止）；路径不同（移动过文件）与换模型仅警告继续。完成/中断在日志区域输出「续做起点 mm:ss、本次新增 N 条、累计共 M 条」；从头重做 = 手动删除 `X.ass.cache` 与 `X.ass` 后再点；缓存读取失败、续做起点越界、ASS 损坏、提取失败、空识别均走错误通道提示。**线程回收**：剪辑窗口后台 worker（制作/一键字幕/导出）均不设 parent——窗口 WA_DeleteOnClose 销毁不连带销毁运行中的 QThread（消除 CRITICAL destroyed-while-running），完成经 finished→deleteLater 自回收，closeEvent 统一先 stop 再短暂 wait（3s 超时放行）。

**一键字幕的字幕规则**：每行中文最多 16 字（按非空白字符数计，含标点）；断行优先句末标点 → 句中标点 → 空格 → CJK 硬切兜底（ASCII 词内不落刀，不可分割的超长英文词允许超宽）；行显示至下一行起点、至多 5 秒（末行无后续时放宽 5 秒；间隙充足时自动满足 ≥1 秒，紧邻后续行时防重叠优先、可能短于 1 秒）；连续文本行时长随语音节奏（句 span 按行字数加权分摊），正常语速下阅读速度落在约 5–7 字/秒；原文按中文行字数加权切块对应（同句多行为近似对齐）；产物与「加载字幕」兼容（时间轴映射切片）。**提示词与目标语言**：一键字幕的系统提示词由 `subtitle_system_prompt` 配置（默认 `prompts.SUBTITLE_ZH_SYSTEM_PROMPT`，**必须保留「编号|译文」与「/」分行规则**），行宽由 `subtitle_max_line_chars` 配置（默认 16，协议超宽判定与分行兜底同用）；批量与逐句回退共用同一提示词，首次协议失败后本轮直接逐句（避免每组浪费一次注定失败的请求）；「制作字幕」整句翻译读取 `system_prompt`（与悬浮窗翻译同源）。目标为外文时需同时调整提示词与行宽（英文建议 32–42）；分行断点已支持 ASCII 句号（小数/缩写保护）。设置窗口「确定」热重载后，已打开的剪辑窗口经 `EditorWindow.update_config` 替换配置引用——后续点「制作字幕」/「一键字幕」立即用新提示词，无需重开窗口；运行中的任务保持启动时快照。**已知限制**：无词典场景 CJK 长串硬切可能词内断开（记 warning，翻译协议正常返回时不触发）；识别阶段中断/空识别不写入条目（仅缓存保留，ASS 不创建）；编排阶段中断保留已写条目且缓存可重放；识别/翻译期间其余 API 请求被互斥阻塞；放弃 ASR 收尾等待后 SDK 后台线程可能延迟进程退出（罕见，仅发生在停止后服务端仍在 flush 时）；续做回溯窗口（3 秒）短于单句长度且中断点在句中很深时，续做首句仍可能缺头部——可将 `RESUME_OVERLAP_S` 增大至 5 秒缓解；识别缓存损坏行跳过可能丢个别句（记 warning）；ass_done 缓存重放编排会重复翻译调用（幂等但消耗 API）；ASS 兜底续做产生的缓存仅含续做段句子——该场景删除 ASS 保留缓存重建会丢失续做前条目，请同时删除两者。

## 5. 与宿主的降级关系

- PyAV 缺失：录制降级提示「视频录制不可用：视频组件初始化失败」；剪辑窗口内解码/导出/字幕功能不可用并提示；
- SDL2（pysdl2-dll）缺失：播放引擎不可用提示；全屏可走 qt 回退；
- 无录音库：录制降级仅视频。

## 交叉链接

- 音轨截取与合并实现细节：本文 §1 / [asr.md](asr.md) §1
- 制作字幕的 ASR 客户端：[asr.md](asr.md)
- 一键字幕复用的实时识别链路与三键配置：[asr.md](asr.md) §4/§5
- 全屏渲染路径配置：[config.md](config.md)
