# 截图翻译与视觉识别

对应源码：`src/renpy_overlay/screenshot/` 功能包 + 宿主侧 `stream/screenshot_flow.py`。测试：`test_screenshot_processing.py`、`test_screenshot_store.py`、`test_screenshot_vision.py`、`test_screen_capture.py`、`test_screenshot_hotkeys.py`、`test_mouse_lock.py`、`test_remote_screenshot.py`、`test_remote_screenshot_multi.py`、`test_remote_automation.py`、`test_remote_automation_multi.py`、`test_screenshot_batch.py`、`test_screenshot_window_visual.py`、`test_screenshot_history.py`。

## 1. 截图窗口（window.py / window_visual.py）

- 最多 12 个截图窗口（`MAX_WINDOWS = 12`，与 `layout.MAX_SCREENSHOT_WINDOWS` 同源），边框按**红/红橙/橙/橙黄/黄/黄绿/绿/蓝绿/蓝/蓝紫/紫/紫红** 12 色依次分配；可拖动、八向拉伸、双击锁定；
- `window_visual.py` 提供窗口绘制与边缘检测纯函数（离线测试锁定视觉行为：pen 2px、alpha 180）；
- 双击锁定后**单击即截取该区域**发起截图翻译；双击解锁不打断在途截图翻译（区别于流式窗：双击解锁流式窗会中止在途翻译）。

## 2. 屏幕抓取（capture.py）

- Pillow `ImageGrab.grab(all_screens=True)` 截取整个虚拟屏，再按 `bbox - 虚拟屏原点` 裁剪——天然支持多显示器副屏负坐标；虚拟屏原点经 `GetSystemMetrics(SM_XVIRTUALSCREEN/YVIRTUALSCREEN)` 获取（失败回退 (0,0)）；
- bbox 一律为 Windows **物理像素**（进程已启用 Per-Monitor DPI 感知，与 `win32api.window_rect` 同一坐标系）；区域无效（right ≤ left 等）抛 `ValueError` 由调用方提示。

## 3. 图像纯函数处理（processing.py）

与 GUI / 线程完全解耦，只收发 `PIL.Image` / bytes：

| 函数 | 行为 | 关键常量 |
| --- | --- | --- |
| `constrain_aspect_ratio` | 宽高比约束到 0.10~10.00：过宽在底边、过高在侧边**白像素填充** | `MIN/MAX_ASPECT_RATIO = 0.10 / 10.00` |
| `scale_to_percent` | 等比缩放到原像素面积的 percent%（`scale = sqrt(面积比)`，LANCZOS） | 配置 `screenshot_compress_percent`，默认 10 |
| `make_thumbnail` | 像素数超 10w 才等比缩小，不放大 | `THUMBNAIL_MAX_PIXELS = 100_000` |
| `encode_jpeg_bytes / encode_jpeg_base64` | JPEG 编码（非 RGB/L 模式先转 RGB） | 原图/缩略图均 `JPEG_QUALITY = 90` |

设计说明：不做对比度增强与灰度化——识图交给 vision 模型，保留原始色彩信息更利于界面文字识别。

## 4. vision 识图客户端（vision.py）

- 请求体：OpenAI 多模态 `image_url`（`data:image/jpeg;base64,...`）+ `text` 指令，非流式，`temperature 0.2`；思考模式三方方言与文本翻译同一套（见 [translation.md](translation.md) §1）；
- 独立三键配置：`api_base_url_vision` / `model_vision` / `api_key_vision`（空值回退主链路 / 自动发现，见 [config.md](config.md)）；
- `translate_image`：指令默认 `DEFAULT_SCREENSHOT_PROMPT`（"把图片中的全部文字翻译成简体中文。只输出中文译文本身……"）——刻意**不提"保持原始格式/顺序"**（实测 qwen3.5-vl 会被这句带偏，只输出识别不翻译）；该文案可由 `screenshot_prompt` 覆盖（空/空白回退默认），手动与遥控两条链路共用 `_vision_prompt_options()` 取参；
- **结果校验与强化重试**（`translate_image_verified`）：`looks_untranslated` 纯函数按非空白字符中 CJK 占比 < 0.25 判定"疑似未翻译"；未通过则用 `screenshot_retry_prompt`（默认 `RETRY_SCREENSHOT_PROMPT`）强化指令重试一次（重试结果无论是否通过都返回并记 WARNING；同一请求最多两次 API 调用；`abort_check` 返回 True 时放弃重试）；
- **目标语言非中文**：静态阈值必然误判，需把 `screenshot_verify_translation` 置 `false`（`translate_image_verified(verify=False)` 直接返回首轮结果，单次请求、无重试 WARNING）；
- **缓存失效**：遥控器自动化缓存（内存 + `screenshot.db` 签名缓存）按画面签名命中，不含提示词维度——提示词指纹变化时由宿主清空重建（`overlay_meta` 表记录 `screenshot_profile`，首次运行只记录不清空）；
- `recognize_image`：平级独立链路，只识别返回图中文字原文（`DEFAULT_OCR_PROMPT`），供 AI 对话 OCR 等复用。

## 5. 截图翻译流程（stream/screenshot_flow.py 宿主侧）

1. 双击锁定截图窗后单击 → 检查抓屏时序锁与 `screenshot` 域容量（同域单飞；文本翻译/对话/识曲等其他域不再阻塞）；
2. **隐藏-截屏-恢复时序**：`QuickMenu.hide_all` 隐藏全部截图窗与提示窗（含遥控 A/B）→ 等待 `SCREENSHOT_DWM_SETTLE_SECONDS = 0.18`（约 10 个 60Hz 合成周期，防止抓到刚隐藏窗口的 DWM 旧帧残影）→ `capture_region` 截屏 → finally 恢复显示（快捷键锁定态只恢复提示窗不放出截图窗）；
3. 后台线程：`constrain_aspect_ratio` → `scale_to_percent` → `encode_jpeg_base64` → `translate_image_verified`（vision 三键）；
4. 译文经队列回主线程、再经上屏仲裁队列显示在正文窗；**成功**后原图（JPEG Q90）与 ≤10w 像素缩略图存入 `screenshot.db`（**不写翻译两级缓存**）；**失败**清除内存图像并提示「翻译失败」。

AI 对话 OCR 复用同一套隐藏-截屏-恢复时序（见 [ai-chat.md](ai-chat.md)）。

## 6. 快捷键模式（hotkeys.py + frame_overlay.py）

- 菜单开关（默认关）。开启后：整体隐藏全部截图窗口并锁定布局（`lock_layout`/`unlock_layout`/`locked_windows`），为每个已双击锁定的截图区域显示**等大小全穿透提示窗口**（`frame_overlay.py`：几何与截屏抓取范围精确重合、彩色边框画在内沿零偏移；窗口标志在 `show()` 之前一次固定，运行时只 show/hide/setGeometry/重绘，绝不切换标志——运行时切换会触发 Qt 隐藏窗口与原生样式重算，是穿透失效迭代的根源）；
- 注册全局热键：主开关键 `hotkey_main`（默认 `alt+t`）+ 窗口键 1-12（`hotkey_window_1..12`，对应 12 色窗口，`DEFAULT_WINDOW_HOTKEYS`）：默认仅 1-8 绑定数字 "1".."8"，9-12 默认空串 = 未绑定（注册阶段安全跳过、不可触发，不报警不抛异常）；非空但无法解析的串仍按既有策略回退默认并记 WARNING；
- 主开关**开启**后按数字键：命中"模式开启时已双击锁定的窗口"等同该窗口锁定态左键——按窗口**现取几何坐标**触发截图翻译；主开关**关闭**时按数字键仅提示主开关状态；关闭模式注销全部热键并恢复布局；
- ⚠️ **已知引擎级行为**（A/B 对照实测）：含 Ctrl 的快捷键在 Ren'Py 游戏内触发后即使全部松开，游戏仍持续快进（Ctrl 是 Ren'Py 快进键）——与是否运行本工具无关，属 Ren'Py 输入栈自身行为，程序侧补发 key-up 无法治愈；主开关键含 Ctrl 时开启会提示规避，建议改用不含 Ctrl 的组合（如 `alt+f9`）；锁鼠标逃脱键同理默认 `alt+o`；
- `parse_hotkey` 纯函数解析键位字符串，非法格式在 config 层回退默认值。

## 7. 锁鼠标区域（mouse_lock.py / mouse_lock_window.py / mouse_lock_indicator.py）

- 菜单「锁鼠标区域: 关/开」（默认关）：窗口化运行游戏时把鼠标活动范围限制在框选区域内；
- 开启后出现灰色边框（#808080）范围窗口（可拖动、八向拉伸）；**双击锁定生效**：范围窗口隐藏，由等大小的鼠标穿透提示窗口替换（边框精确显示框选范围不外扩一个像素，与 frame_overlay 同一做法）；`ClipCursor` 限制鼠标，**每 200ms 周期重申**（对抗 Alt+Tab / 其它程序覆盖 ClipCursor）；
- 窗口隐藏后无法双击解锁 → 逃脱热键 `hotkey_mouse_escape`（默认 `alt+o`）为保底退出：功能开启期间全程注册，按下即解除限制、销毁提示窗并恢复范围窗可拖拽状态（可再次双击锁定，解锁无提示）；菜单再点「关」彻底销毁两窗口；
- 与截图布局锁定互不影响（lock_layout 系列不隐藏或捕获本功能窗口）；状态机（开关联动热键注册、双击锁定/逃脱热键解锁、ClipCursor 施加与解除、提示文案）由 `tests/test_mouse_lock.py` 全 stub 离线验证。

## 8. 遥控截图（remote_screenshot.py / remote_screenshot_window.py）

- 配置 `remote_screenshot_enable`（默认开）——**快捷键模式的附属功能**：进入快捷键模式时生成一个触发器 A + N 个瞄准器 B（N = `remote_screenshot_aimer_count`，默认 1，上限 12 = 可创建的截图区域窗口数，构造期注入改后需重启）：
  - 窗口 A（触发器）：无边框纯色半透明粉圆 `#F7A8B8`，直径 `remote_screenshot_diameterA`（默认 50，最小 20）；
  - 窗口 B（瞄准器）：同色边框 + 黑色半透明蒙版的圆形，直径 `remote_screenshot_diameterB`；多实例外观不区分（装填态 = 正方形 + 区域边框色即为标识）；
- **装填**：把 B 拖到已双击锁定的截图区域上——B 变正方形（边长 = 直径、中心点重合，几何尺寸不变）且边框色变为该区域窗口颜色；拖到未锁定区域不变形并忽略触发；与多个锁定区域相交时**第一个进入的驻留生效**，离开后恢复圆形；
- **同区域互斥（多瞄准器）**：任一截图区域至多被一个瞄准器装填——驻留优先，未驻留瞄准器按 B 创建序抢占第一个相交且未被占用的区域；命中已被其他瞄准器占用的区域时保持圆形并记一次 INFO 日志（拖拽中不刷屏）；某瞄准器释放区域后，全量重估使悬停中的其他瞄准器可立即抢占；
- 单击窗口 A = 对**全部已装填瞄准器**按截图区域创建序批量发起截图翻译（复用 §5 时序：一次隐藏周期内抓全区域 → 恢复 → 后台按 `screenshot_api_concurrency` 并发调 API → 本地汇总）；装填目标已销毁的在触发时就地回收（恢复圆形 + 日志）；退出快捷键模式即销毁 A/B；
- **批量上屏格式**：装填数 = 1 与改造前完全一致（纯文本、空白/换行零差异）；装填数 > 1 时行首为对应区域边框色的圆角色块（边长 = 字形盒高 ×0.6、圆角同蒙版），色块后以空格间隔衔接该区域译文，各区域按创建序各占新行；单区域失败（余额不足/网络错误/空文本等）以错误文案/「无文本」占位显示，不中断批量、不丢弃已成功结果；译文内嵌换行在显示层压平为空格（落盘仍存原始文本）；「捕获」按钮取到的为压平纯文本（区域间换行，不含色块）；
- 落盘粒度不变：`screenshot.db` 按区域逐条插入（创建序；单条失败记日志继续）；
- 该功能与快捷键模式**主开关相互独立**——主开关关闭时遥控截图照常工作。

## 9. 遥控器自动化（remote_automation.py）

配置 `remote_screenshot_interval`（默认 0.5s，最小 0.1）/ `remote_cache_size_count`（默认 50 条，最小 1）。基于遥控截图的自动化截屏翻译：

- 开启（快捷菜单「遥控器自动化: 开」）后单击 A = 对装填区域启动第一轮截图翻译并进入自动状态：按周期间隔截图，**画面变化检测**通过才进入翻译——感知签名算法为网格灰度感知签名（**32x16 均值网格**，aHash 家族；容忍屏幕噪点与 OLED 防烧屏像素偏移，对「大画面小字幕」的内容变化敏感）；
- 自动化域并发上限为 `screenshot_api_concurrency`（默认 3，1=恢复串行）；不再被文本翻译/对话/识曲阻塞，但会避开手动截图的抓屏时序锁。API 繁忙期间保持变化状态、通畅后先把新截图查**内存缓存**（循环队列，仅存签名↔译文，命中直接上屏、新内容顶掉最早内容），未命中才提交 API；
- 自动状态中再次单击 A = **重启一轮**（周期继续）：作为缓存错误命中的人工兜底，重启轮**跳过两级缓存与稳定观察**强制发起一次 API 翻译（决议 A5 的自然延伸）；B 离开装填区域或切换目标即停止自动并等待再次点击 A；B 装填期间自动隐藏该区域的线框提示；
- 自动化全程**不隐藏任何窗口**（无反复隐藏/显示的爆闪）；「隐藏遥控器」隐藏/恢复 A/B（自动化不中断）；关闭自动化仅停周期截图、保留遥控截图原有单击功能；退出快捷键模式自动化自动复位为关；
- 自动化截图翻译**成功即写 screenshot.db**（与手动同一落库规则；缓存命中不发 API、不重复写库）；
- **持久化缓存（可选，默认关）**：`remote_cache_persist_enable`（默认 false）开启后命中顺序升级为「内存 → 数据库（`screenshot.db` 的 `screenshot_signature_cache` 表）→ API」，跨会话复用同一画面的译文。命中判据为**零超阈格**（32x16 网格逐格灰度差全部 ≤8，宁漏命中不误命中）；空白/纯色画面（签名极差 < 16，如黑场转场）拒写；命中直接上屏、不发 API、不入历史库，仅刷新条目活跃时间戳。写入时相似条目覆盖不新增；超上限（`remote_cache_db_size_count`，默认 40000，满库约 40MB）按**冷端随机水位淘汰**——仅在按活跃时间戳最旧的一半候选内等距随机采样删至 95% 水位（新条目结构性免疫、重玩旧章节不被整段挤出）。手动单击截图翻译与快捷键截图翻译**始终走 API 不查缓存**，不受本开关影响。
- **稳定窗口（打字机过滤）**：`remote_settle_frames`（默认 3）——判变通过后不立即翻译，连续 N 帧画面与候选相似才提交（interval=0.5s 下确认窗 (N-1)×0.5=1.0s，覆盖 Ren'Py 标点停顿防半句误触发）；打字机逐字输出期间候选持续刷新，**中间态零提交、零写缓存**；N=1 退化为判变即提交的现状行为。稳定观察期间触发器 A 叠加显示主题色刷新图标并循环旋转（30fps，1 秒/圈），停顿结束（提交/取消/停止周期/退出快捷键模式）立即停转并复位角度；图标缺失或 QtSvg 不可用时自动降级为无图标。已知局限：零超阈格判据对「同版式、字数相近的不同台词」存在误命中可能（32x16 均值量化的分辨率极限），此时再次单击 A 强制 API 翻译即可纠正。
- **多瞄准器（装填数 > 1）**：A 单击携带按区域创建序排序的装填目标列表进入批量轮——统一轮询（每 tick 一次抓取全部区域，抓屏前仅隐藏一次瞄准器组）+ 各瞄准器**独立判变**（自有基准/稳定观察/变化状态；任一观察中 A 的旋转图标亮，全部退出才停转）+ **并发提交**（上限 `screenshot_api_concurrency`，按创建序投递，回执后续投）+ **整轮汇总一次上屏**：所有区域回执（成功/失败/空文本）到齐后，按区域创建序以行首色块各占一行一次上屏；失败区域显示「翻译失败：…」占位、空文本显示「（无文本）」；任一区域超时由看门狗（API 超时 + 15s，最多 120s）补齐占位收尾；无在途/无就绪/无待判变/无观察中时收拢（全部成功标题「翻译完成」、含失败标题「翻译失败」），下一变化开启新轮。缓存命中与 API 结果同入本轮汇总（命中不占在途槽）；重启轮跳过两级缓存强制提交；任一瞄准器装填变化或目标销毁 → 停止周期并复位批量轮（roster 由下一次 A 单击重建）。单装填（len==1）走既有单值机制，行为逐行不变。

## 10. 截图历史窗口（history_window.py）与原图查看（viewer_window.py）

- 常规窗口浏览 `screenshot.db`：左上年/月/日下拉（年范围取首末记录、日智能平闰年）+ 首末记录日期标签；左中缩略图条带（滚轮上滚看早期/下滚看后期、按住左键拖动浏览；中垂线扫到的缩略图停留 1s 自动选中、左键点击跳过延迟直接选中）；左下选中记录译文；右侧原图；
- 导出：日期行右侧「导出/全部导出」把选中/全部记录的原图原始字节写入与 `screenshot.db` 同级的 `renpy_overlay_cache/screenshot/`（文件名 `<id>.<ext>`，扩展名按 BLOB 魔数判定，不重编码不缩放；重名一律跳过绝不覆盖，前台静默仅记日志）；
- `viewer_window.py`：原图全尺寸查看弹窗（无边框置顶、左键拖拽移动、单击任意位置关闭；位移 ≤ `CLICK_MOVE_TOLERANCE = 4` 判单击防误触）。

## 交叉链接

- screenshot.db 表结构：[history-and-storage.md](history-and-storage.md)
- vision 三键配置：[config.md](config.md)
- 视觉 API 请求体方言：[translation.md](translation.md) §1
