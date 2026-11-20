"""截图翻译与遥控器自动化的门面 Mixin：视觉链路（隐藏-抓屏-恢复时序）。

宿主依赖（经 ``self`` 访问，由 :class:`StreamOverlayCore.__init__` 初始化）：
``_closed`` / ``_lanes`` / ``_lane_stops`` / ``_batch_aggregator`` /
``_content_epoch`` / ``_capture_in_progress`` / ``_config`` / ``_queue`` /
``_screenshot_store`` / ``_screenshot_suppress`` / ``_quick_menu`` /
``_remote_screenshot`` / ``_remote_automation`` / ``_visible`` /
``_body_hwnd`` / ``_title_hwnd`` / ``_body_window``，以及 ``_start_lane`` /
``_finish_lane`` / ``_update_title`` / ``_display_text``。
"""

from __future__ import annotations

import logging
import queue
import threading
import time

from PyQt6.QtCore import QTimer

from .. import win32api
from ..screenshot import (
    capture_region,
    constrain_aspect_ratio,
    encode_jpeg_base64,
    encode_jpeg_bytes,
    make_thumbnail,
    scale_to_percent,
)
from ..screenshot.remote_automation import signature_means, signature_to_bytes
from ..screenshot.vision import translate_image_verified
from .api_display import display_api_segments, display_api_text
from .api_lanes import (
    DOMAIN_REMOTE_AUTO,
    DOMAIN_SCREENSHOT,
    DOMAIN_SCREENSHOT_BATCH,
    LaneTicket,
)
from .constants import SCREENSHOT_DWM_SETTLE_SECONDS

logger = logging.getLogger("renpy_overlay.stream_window")

#: 多区域批量上屏：单区域未识别到文本时的占位文案（需求：错误/空文本作为
#: 对应区域的返回内容，不中断批量、不丢弃已成功结果）
BATCH_EMPTY_TEXT_PLACEHOLDER = "（无文本）"
#: 批量错误文案前缀（沿用链路错误原文 str(exc)，仅加统一前缀）
BATCH_ERROR_PREFIX = "翻译失败："


class ScreenshotFlowMixin:
    """截图翻译、AI 对话 OCR 抓屏共用时序、遥控器自动化提交与收尾。"""

    def _capture_locked_region(self, window, on_done) -> None:
        """隐藏窗口抓取双击锁定截图窗口区域的干净画面（主线程，AI 对话 OCR 用）。

        与截图翻译同一时序（需求「逻辑一致性」）：识别画面不能包含截图窗自身
        的半透明遮罩与彩色边框，也须防流式窗与截图窗重叠时的残影混入 —— 先
        隐藏截图窗与流式窗，等 DWM 移除旧帧后抓屏，再按 hide 前几何恢复显示。
        ``on_done(image | None)`` 在主线程回调；与手动/批量截图共用抓屏
        时序锁（``_capture_in_progress``），锁被占用时回调 None 由调用方
        按 OCR 失败收尾。
        """
        if self._closed:
            on_done(None)
            return
        if self._capture_in_progress:
            logger.info("已有抓屏时序在途，取消本次 OCR 抓屏")
            on_done(None)
            return
        try:
            bbox = win32api.window_rect(window.hwnd)
        except Exception:  # pragma: no cover - 窗口销毁竞态
            logger.warning("无法定位截图窗口区域，取消本次抓屏")
            on_done(None)
            return
        self._capture_in_progress = True
        self._screenshot_suppress = True
        self._quick_menu.hide_all()
        self._remote_screenshot.hide_windows()  # A/B 随抓屏一并隐藏（与截图翻译同一时序）
        was_visible = self._visible
        saved_rects = None
        if was_visible:
            try:
                saved_rects = (
                    win32api.window_xywh(self._body_hwnd),
                    win32api.window_xywh(self._title_hwnd),
                )
            except Exception:  # pragma: no cover - 窗口销毁竞态
                saved_rects = None
            self._set_visible(False)
        QTimer.singleShot(
            int(SCREENSHOT_DWM_SETTLE_SECONDS * 1000),
            lambda: self._capture_restore_then(bbox, on_done, saved_rects, was_visible),
        )

    def request_screenshot_translation(self, window) -> None:
        """截图窗口锁定态单击（主线程）：抓屏锁 → 隐藏 → 截图 → 恢复 → 后台翻译。

        截图域内单飞（防同一隐藏周期被并发抓屏打乱），但不阻塞文本翻译/
        对话/识曲等其他域；抓屏期间 ``_capture_in_progress`` 阻止其他抓屏。
        截图始终走 API、不检索缓存，成功不写两级缓存（需求）。
        """
        if self._closed:
            return
        if self._capture_in_progress:
            logger.info("已有抓屏时序在途，忽略本次截图翻译")
            return
        try:
            bbox = win32api.window_rect(window.hwnd)
        except Exception:  # pragma: no cover - 窗口销毁竞态
            logger.warning("无法定位截图窗口区域，忽略本次截图翻译")
            return
        started = self._start_lane(DOMAIN_SCREENSHOT)
        if started is None:
            return
        ticket, stop = started
        epoch = self._content_epoch
        seq = ticket.seq
        self._capture_in_progress = True
        self._update_title("截图翻译中，翻译速度会更慢...")
        # 截图时短暂隐藏截图窗口与流式窗口，截图后发送 API 前恢复（需求时序）。
        # 记录 hide 前的物理几何（xywh，与 move_window 参数格式一致）：show() 可能
        # 重应用 Qt 逻辑几何，而锁定态下跟随循环不做 move_window 矫正，漂移会永久
        # 残留（曾因把 GetWindowRect 的 ltrb 直接当 xywh 传入导致标题窗高度暴增、
        # 文字绘制到窗口垂直中央而"跑到正文窗下方/不可见"）
        self._screenshot_suppress = True
        self._quick_menu.hide_all()
        self._remote_screenshot.hide_windows()  # 遥控截图 A/B 随截图一并隐藏（需求）
        was_visible = self._visible
        saved_rects = None
        if was_visible:
            try:
                saved_rects = (
                    win32api.window_xywh(self._body_hwnd),
                    win32api.window_xywh(self._title_hwnd),
                )
            except Exception:  # pragma: no cover - 窗口销毁竞态
                saved_rects = None
            self._set_visible(False)
        # SW_HIDE 返回后 DWM 合成树可能尚未移除窗口（屏幕 DC 仍可抓到旧帧），与
        # 流式窗重叠时截图会混入悬浮窗画面。用单发定时器等合成周期后再抓屏：
        # 等待期间主线程照常泵事件（打字机动画与鼠标不冻结），避免整段 sleep 卡 UI
        QTimer.singleShot(
            int(SCREENSHOT_DWM_SETTLE_SECONDS * 1000),
            lambda: self._capture_after_hide(
                ticket, epoch, seq, bbox, stop, saved_rects, was_visible
            ),
        )

    def _capture_after_hide(
        self, ticket, epoch: int, seq: int, bbox, stop, saved_rects, was_visible: bool
    ) -> None:
        """延迟抓屏终点（主线程）：抓屏 -> 恢复窗口显示 -> 起后台翻译线程。"""
        self._capture_restore_then(
            bbox,
            lambda image: self._start_screenshot_worker(ticket, epoch, seq, image, stop),
            saved_rects,
            was_visible,
        )

    def _start_screenshot_worker(
        self, ticket, epoch: int, seq: int, image, stop: threading.Event
    ) -> None:
        """抓屏回调（主线程）：失败收敛为翻译失败，成功则起后台翻译线程。"""
        if image is None:
            self._finish_lane(ticket)
            self._update_title("翻译失败")
            return
        logger.info("发起截图翻译（seq=%d，区域 %dx%d）", seq, image.width, image.height)
        api_options = {  # 视觉链路基址/模型/密钥独立于文本链路（基址空则跟随主链路）
            "base_url": self._config.api_base_url_vision or self._config.api_base_url,
            "timeout": self._config.api_timeout,
            "model": self._config.model_vision,
            "api_key": self._config.api_key_vision,
            "enable_thinking": self._config.enable_thinking,
            "reasoning_effort": self._config.reasoning_effort,
            **self._vision_prompt_options(),
        }
        thread = threading.Thread(
            target=self._screenshot_worker,
            args=(ticket, epoch, seq, image, stop, api_options),
            name=f"screenshot-translate-{seq}",
            daemon=True,
        )
        thread.start()

    def _capture_restore_then(self, bbox, on_done, saved_rects, was_visible) -> None:
        """抓屏并恢复窗口显示（主线程）：失败回调 None，成功回调 PIL Image。

        截图翻译与 AI 对话 OCR 共用的抓屏时序终点：finally 中的恢复逻辑
        （截图窗 show_all、流式窗按 hide 前物理几何原样还原）与隐藏侧
        一一对应；窗口已关闭时直接返回、不再回调。回调在主线程同步执行。
        """
        if self._closed:
            self._capture_in_progress = False
            return
        image = None
        try:
            image = capture_region(bbox)
        except Exception as exc:
            logger.warning("屏幕截图失败：%s", exc)
        finally:
            self._restore_windows_after_capture(saved_rects, was_visible)
        on_done(image)

    def _restore_windows_after_capture(self, saved_rects, was_visible) -> None:
        """抓屏后的统一恢复（单区域/批量/OCR 共用，与隐藏侧一一对应）：

        截图窗 show_all、A/B 无条件恢复（不受布局锁定分支影响）、流式窗
        按 hide 前物理几何原样还原（show() 可能重应用 Qt 逻辑几何，锁定态
        无人矫正，必须显式还原）；同时释放抓屏时序锁。
        """
        self._screenshot_suppress = False
        self._capture_in_progress = False
        self._quick_menu.show_all()
        self._remote_screenshot.show_windows()  # A/B 无条件恢复（不受布局锁定分支影响）
        if was_visible:
            self._set_visible(True)
            if saved_rects is not None:
                # 用 hide 前的物理几何原样恢复（锁定态无人矫正几何，必须显式还原）
                try:
                    win32api.move_window(self._body_hwnd, *saved_rects[0], topmost=True)
                    win32api.move_window(self._title_hwnd, *saved_rects[1], topmost=True)
                except Exception:  # pragma: no cover - 窗口销毁竞态
                    pass

    def _vision_prompt_options(self) -> dict:
        """截图提示词与校验开关（手动/遥控两条链路共用，避免只改一处漂移）。

        三个键均在请求时现取 ``self._config``：设置窗口热重载后立即生效。
        """
        return {
            "instruction": self._config.screenshot_prompt,
            "retry_instruction": self._config.screenshot_retry_prompt,
            "verify": self._config.screenshot_verify_translation,
        }

    def _screenshot_worker(
        self, ticket, epoch: int, seq: int, image, stop: threading.Event, api_options: dict
    ) -> None:
        """后台线程：宽高比约束副本 → 压缩至配置百分比 → vision API → 结果入队。

        原始截图与副本均为线程局部变量：翻译失败随 return 自然清除（需求）；
        成功时在回传前生成 ≤10w 像素缩略图，主线程只负责展示与落库。
        """
        try:
            ratio_image = constrain_aspect_ratio(image)
            api_image = scale_to_percent(ratio_image, self._config.screenshot_compress_percent)
            jpeg_base64 = encode_jpeg_base64(api_image)
            if stop.is_set():
                return  # 已作废：不再发起请求
            # 带结果校验：模型偶发"只识别不翻译"（返回英文原文），
            # CJK 占比过低时自动用强化指令重试一次
            text = translate_image_verified(jpeg_base64, abort_check=stop.is_set, **api_options)
            if stop.is_set():
                return
            thumbnail = make_thumbnail(image)
            self._queue.put(
                (
                    "screenshot_done",
                    {
                        "ticket": ticket,
                        "epoch": epoch,
                        "seq": seq,
                        "text": text,
                        "original_jpeg": encode_jpeg_bytes(image),
                        "thumb_jpeg": encode_jpeg_bytes(thumbnail),
                    },
                )
            )
        except Exception as exc:  # 网络/协议/图像错误统一收敛为失败结果
            if stop.is_set():
                return
            logger.debug("截图翻译失败（seq=%d）：%s", seq, exc)
            self._queue.put(
                (
                    "screenshot_fail",
                    {"ticket": ticket, "epoch": epoch, "seq": seq, "error": str(exc)},
                )
            )

    def _handle_screenshot_done(self, item: dict) -> None:
        """主线程：校验域 ticket/世代 → 上屏队列 → 原图/缩略图落库（不写缓存）。

        截图翻译成功/失败与单击/自动翻译共用同一组标题文案（「翻译完成」/
        「翻译失败」）；跳过注入模式下文本翻译入口已禁用，该组文案仅由截图
        翻译触发（需求：共用提示需处理——入口禁用后不产生歧义）。
        """
        ticket = item.get("ticket")
        seq = item.get("seq")
        lanes = getattr(self, "_lanes", None)
        if lanes is not None and isinstance(ticket, LaneTicket):
            current = lanes.is_latest(ticket)
            finish_lane = getattr(self, "_finish_lane", None)
            if finish_lane is not None:
                finish_lane(ticket)
        else:
            current = seq == self._translation_seq
        if not current:
            logger.info("截图翻译结果已过期（ticket=%s），丢弃", ticket)
            return
        epoch = int(item.get("epoch", getattr(self, "_content_epoch", 0)))
        if epoch < int(getattr(self, "_content_epoch", 0)):
            logger.info("截图翻译结果内容世代已过期（seq=%s），丢弃", seq)
            return
        text = str(item.get("text") or "").strip()
        if not text:
            logger.warning("截图翻译返回空文本，保持当前显示")
            self._update_title("翻译失败")
            return
        display_api_text(
            self,
            DOMAIN_SCREENSHOT,
            ticket if ticket is not None else int(seq or 0),
            epoch,
            text + "\n",
            "翻译完成",
        )
        logger.info("截图翻译完成（seq=%d，译文 %d 字），已进入上屏队列", seq, len(text))
        if self._screenshot_store is None:
            return  # 数据库不可用：仅显示不入库
        record_id = self._screenshot_store.insert(
            ts=int(time.time() * 1000),  # 13 位毫秒时间戳（需求）
            ocr_text=text,
            img_original=bytes(item.get("original_jpeg") or b""),
            img_thumbnail=bytes(item.get("thumb_jpeg") or b""),
        )
        if record_id is None:
            logger.warning("截图记录入库失败，仅保留正文显示")

    def _handle_screenshot_fail(self, item: dict) -> None:
        """主线程：截图翻译失败收尾（提示与单击/自动一致；内存图像已随 worker 释放）。"""
        ticket = item.get("ticket")
        seq = item.get("seq")
        lanes = getattr(self, "_lanes", None)
        if lanes is not None and isinstance(ticket, LaneTicket):
            current = lanes.is_latest(ticket)
            finish_lane = getattr(self, "_finish_lane", None)
            if finish_lane is not None:
                finish_lane(ticket)
        else:
            current = seq == self._translation_seq
        if not current:
            logger.info("截图翻译失败结果已过期（ticket=%s），丢弃", ticket)
            return
        logger.warning("截图翻译失败：%s", item.get("error"))
        self._update_title("翻译失败")

    # -- 遥控截图批量链路（多瞄准器：一次隐藏周期抓全部区域 + 并发/串行 API） ----

    def request_screenshot_translation_batch(self, targets) -> None:
        """遥控截图批量入口：单装填零变化委托；多装填批量编排（批次域单飞）。

        len==1 直接走既有单窗口入口（需求：装填数为 1 时行为与当前完全
        一致，含纯文本格式与空白/换行差异）。len>1 时：抓屏锁检查 →
        批次域占用一个槽位 → 同一套隐藏时序内逐目标抓取（单目标 bbox
        失败记该槽错误占位，不影响其余）→ 恢复显示 → 后台翻译（阶段一
        仍串行，阶段三改为并发）→ "screenshot_batch_done" 入队汇总收尾
        （行首色块上屏 + 逐区域落库）。
        """
        if len(targets) <= 1:
            if targets:
                self.request_screenshot_translation(targets[0])
            return
        if self._closed:
            return
        if self._capture_in_progress:
            logger.info("已有抓屏时序在途，忽略本次批量截图翻译")
            return
        bboxes: list = []
        for window in targets:
            try:
                bboxes.append(win32api.window_rect(window.hwnd))
            except Exception:  # pragma: no cover - 窗口销毁竞态
                logger.warning("无法定位截图窗口区域，该区域按错误占位处理")
                bboxes.append(None)
        colors = [getattr(window, "border_color", None) for window in targets]  # 边框色快照
        started = self._start_lane(DOMAIN_SCREENSHOT_BATCH)
        if started is None:
            return
        ticket, stop = started
        epoch = self._content_epoch
        seq = ticket.seq
        self._capture_in_progress = True
        self._update_title("截图翻译中，翻译速度会更慢...")
        # 隐藏时序与单区域入口一致（需求）：一次隐藏周期覆盖全部区域抓屏，
        # 避免 n 次隐藏/恢复的闪屏；saved_rects 记录 hide 前物理几何（同注释）
        self._screenshot_suppress = True
        self._quick_menu.hide_all()
        self._remote_screenshot.hide_windows()
        was_visible = self._visible
        saved_rects = None
        if was_visible:
            try:
                saved_rects = (
                    win32api.window_xywh(self._body_hwnd),
                    win32api.window_xywh(self._title_hwnd),
                )
            except Exception:  # pragma: no cover - 窗口销毁竞态
                saved_rects = None
            self._set_visible(False)
        QTimer.singleShot(
            int(SCREENSHOT_DWM_SETTLE_SECONDS * 1000),
            lambda: self._capture_batch_after_hide(
                ticket, epoch, seq, bboxes, colors, stop, saved_rects, was_visible
            ),
        )

    def _capture_batch_after_hide(
        self,
        ticket,
        epoch: int,
        seq: int,
        bboxes: list,
        colors: list,
        stop: threading.Event,
        saved_rects,
        was_visible: bool,
    ) -> None:
        """延迟批量抓屏终点（主线程）：同一隐藏周期抓全部区域 → 恢复 → 翻译线程。

        抓屏失败收敛为该槽错误占位（与单区域入口把抓屏失败收敛为整单失败
        不同：批量按区域容错，需求：不得中断批量、不丢弃已成功结果）。
        """
        if self._closed:
            self._capture_in_progress = False
            self._finish_lane(ticket)
            return
        images: list = []
        for bbox in bboxes:
            image = None
            if bbox is not None:
                try:
                    image = capture_region(bbox)
                except Exception as exc:
                    logger.warning("屏幕截图失败：%s", exc)
            images.append(image)
        self._restore_windows_after_capture(saved_rects, was_visible)
        self._start_batch_worker(ticket, epoch, seq, images, colors, stop)

    def _start_batch_worker(
        self, ticket, epoch: int, seq: int, images: list, colors: list, stop: threading.Event
    ) -> None:
        """批量抓屏回调（主线程）：并发上限 1 走串行兼容路径，其余分发区域 worker。

        ``screenshot_api_concurrency=1`` 与旧版逐区域串行完全一致（单一
        ``screenshot_batch_done`` 回执）；>1 时启动 N 个 daemon worker 从
        工作队列取区域并发调 API，结果以 ``screenshot_batch_region`` 逐个
        回主线程，由 BatchAggregator 汇总后一次上屏。
        """
        logger.info("发起批量截图翻译（seq=%d，%d 区域）", seq, len(images))
        api_options = {  # 视觉链路基址/模型/密钥独立于文本链路（与单区域同源）
            "base_url": self._config.api_base_url_vision or self._config.api_base_url,
            "timeout": self._config.api_timeout,
            "model": self._config.model_vision,
            "api_key": self._config.api_key_vision,
            "enable_thinking": self._config.enable_thinking,
            "reasoning_effort": self._config.reasoning_effort,
            **self._vision_prompt_options(),
        }
        concurrency = max(1, int(getattr(self._config, "screenshot_api_concurrency", 1)))
        worker_count = min(len(images), concurrency)
        aggregator = getattr(self, "_batch_aggregator", None)
        if worker_count <= 1 or aggregator is None or not images:
            thread = threading.Thread(
                target=self._screenshot_batch_worker,
                args=(ticket, epoch, seq, images, colors, stop, api_options),
                name=f"screenshot-batch-{seq}",
                daemon=True,
            )
            thread.start()
            return
        aggregator.start(ticket, len(images), colors)
        # 看门狗：API 超时后再留 15s 余量，最多 120s；缺失区域按错误占位收尾
        api_timeout = float(getattr(self._config, "api_timeout", 30.0))
        timeout_s = min(120.0, max(30.0, api_timeout + 15.0))
        QTimer.singleShot(
            int(timeout_s * 1000),
            lambda: self._finalize_batch_timeout(ticket, epoch, seq),
        )
        work: queue.Queue = queue.Queue()
        for index, image in enumerate(images):
            work.put((index, image))
        for number in range(worker_count):
            thread = threading.Thread(
                target=self._screenshot_batch_region_worker,
                args=(ticket, epoch, seq, work, stop, api_options),
                name=f"screenshot-batch-{seq}-{number}",
                daemon=True,
            )
            thread.start()

    def _screenshot_batch_region_worker(
        self,
        ticket,
        epoch: int,
        seq: int,
        work: queue.Queue,
        stop: threading.Event,
        api_options: dict,
    ) -> None:
        """并发区域 worker：从工作队列取一个区域翻译，结果逐个入宿主队列。"""
        while not stop.is_set():
            try:
                index, image = work.get_nowait()
            except queue.Empty:
                return
            result = self._translate_batch_region(image, stop, api_options)
            if stop.is_set():
                return
            self._queue.put(
                (
                    "screenshot_batch_region",
                    {
                        "ticket": ticket,
                        "epoch": epoch,
                        "seq": seq,
                        "index": index,
                        "result": result,
                    },
                )
            )

    def _screenshot_batch_worker(
        self,
        ticket,
        epoch: int,
        seq: int,
        images: list,
        colors: list,
        stop: threading.Event,
        api_options: dict,
    ) -> None:
        """后台线程：按创建序逐区域串行调 vision API（阶段一保持串行）。

        区域失败收敛为该槽错误占位（不中断批量、不丢弃已成功结果）；任一
        区域中止（stop 置位）→ 放弃剩余并丢弃整批（与单区域中止语义一致：
        中途作废的请求不再上屏）。
        """
        results: list[dict] = []
        for image in images:
            if stop.is_set():
                return  # 已作废：放弃剩余区域，整批丢弃
            results.append(self._translate_batch_region(image, stop, api_options))
        if stop.is_set():
            return
        self._queue.put(
            (
                "screenshot_batch_done",
                {
                    "ticket": ticket,
                    "epoch": epoch,
                    "seq": seq,
                    "results": results,
                    "colors": colors,
                },
            )
        )

    def _translate_batch_region(self, image, stop: threading.Event, api_options: dict) -> dict:
        """单区域串行翻译（后台线程）：失败/无图收敛为该槽错误占位。

        原始抓屏与副本随 return 自然释放；成功时生成 ≤10w 像素缩略图随
        结果回传（主线程统一逐区域落库）。
        """
        if image is None:
            return {
                "text": None,
                "error": "无法获取区域画面",
                "original_jpeg": None,
                "thumb_jpeg": None,
            }
        try:
            ratio_image = constrain_aspect_ratio(image)
            api_image = scale_to_percent(ratio_image, self._config.screenshot_compress_percent)
            jpeg_base64 = encode_jpeg_base64(api_image)
            # 带结果校验（与单区域同源）：偶发「只识别不翻译」时强化指令重试一次
            text = translate_image_verified(jpeg_base64, abort_check=stop.is_set, **api_options)
            if stop.is_set():
                return {"text": None, "error": None, "original_jpeg": None, "thumb_jpeg": None}
            thumbnail = make_thumbnail(image)
            return {
                "text": text,
                "error": None,
                "original_jpeg": encode_jpeg_bytes(image),
                "thumb_jpeg": encode_jpeg_bytes(thumbnail),
            }
        except Exception as exc:  # 网络/协议/图像错误收敛为该槽错误占位
            logger.debug("批量截图翻译单区域失败：%s", exc)
            return {
                "text": None,
                "error": str(exc),
                "original_jpeg": None,
                "thumb_jpeg": None,
            }

    def _handle_screenshot_batch_done(self, item: dict) -> None:
        """主线程：串行批量结果收尾（进入统一呈现/落库出口）。"""
        self._present_screenshot_batch(
            item.get("ticket"),
            item.get("epoch"),
            item.get("seq"),
            item.get("results") or [],
            item.get("colors") or [],
        )

    def _handle_screenshot_batch_region(self, item: dict) -> None:
        """主线程：并发区域回执入汇总器；全部到齐后一次上屏/落库。"""
        aggregator = getattr(self, "_batch_aggregator", None)
        if aggregator is None:
            return
        ticket = item.get("ticket")
        try:
            index = int(item.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        results = aggregator.add(ticket, index, item.get("result") or {})
        if results is None:
            return
        colors = aggregator.colors
        aggregator.reset()
        self._present_screenshot_batch(
            ticket,
            item.get("epoch"),
            item.get("seq"),
            results,
            colors,
        )

    def _finalize_batch_timeout(self, ticket, epoch: int, seq: int) -> None:
        """看门狗：并发批次超时，缺失区域按错误占位收尾（幂等）。"""
        aggregator = getattr(self, "_batch_aggregator", None)
        if aggregator is None or aggregator.current_ticket != ticket:
            return
        results = aggregator.finalize_missing(ticket, "请求超时")
        colors = aggregator.colors
        aggregator.reset()
        if results is None:
            return
        logger.warning("批量截图翻译看门狗超时（seq=%s），缺失区域按错误占位收尾", seq)
        self._present_screenshot_batch(ticket, epoch, seq, results, colors)

    def _present_screenshot_batch(
        self, ticket, epoch, seq, results: list[dict], colors: list
    ) -> None:
        """统一批量呈现：ticket/世代校验 → 色块分段上屏 → 逐区域落库。

        上屏格式（需求，装填数 > 1）：行首为对应截图窗口边框色的色块，
        色块后空格衔接该区域识别文本，各区域按创建序各占新行；错误/空
        文本作为对应区域的返回内容占位显示，不中断汇总。标题：全部成功
        「翻译完成」/ 含失败「翻译失败」。落库：成功区域逐条按创建序写入
        screenshot.db（单条失败记日志继续，不影响其余区域）。
        """
        lanes = getattr(self, "_lanes", None)
        if lanes is not None and isinstance(ticket, LaneTicket):
            current = lanes.is_latest(ticket)
        else:
            current = seq == self._translation_seq
        finish_lane = getattr(self, "_finish_lane", None)
        if finish_lane is not None and isinstance(ticket, LaneTicket):
            finish_lane(ticket)
        if not current:
            logger.info("批量截图翻译结果已过期（ticket=%s），丢弃", ticket)
            return
        current_epoch = int(getattr(self, "_content_epoch", 0))
        epoch_value = current_epoch if epoch is None else int(epoch)
        if epoch_value < current_epoch:
            logger.info("批量截图翻译结果内容世代已过期（seq=%s），丢弃", seq)
            return
        segments: list[tuple[object, str]] = []
        ok_count = 0
        for index, result in enumerate(results):
            color = colors[index] if index < len(colors) else None
            error = result.get("error")
            text = str(result.get("text") or "").strip()
            if error:
                segments.append((color, f"{BATCH_ERROR_PREFIX}{error}"))
            elif not text:
                segments.append((color, BATCH_EMPTY_TEXT_PLACEHOLDER))
            else:
                segments.append((color, text))
                ok_count += 1
        failed = len(results) - ok_count
        display_api_segments(
            self,
            DOMAIN_SCREENSHOT_BATCH,
            ticket if ticket is not None else int(seq or 0),
            epoch_value,
            segments,
            "翻译失败" if failed else "翻译完成",
        )
        logger.info(
            "批量截图翻译完成（seq=%s，%d 区域，成功 %d，失败 %d），已进入上屏队列",
            seq,
            len(results),
            ok_count,
            failed,
        )
        self._store_batch_records(results)

    def _store_batch_records(self, results: list[dict]) -> None:
        """批量成功结果逐区域落库（创建序；单条失败记日志继续，不影响其余）。"""
        if self._screenshot_store is None:
            logger.warning("数据库不可用：批量截图翻译仅显示不入库")
            return
        for result in results:
            text = str(result.get("text") or "").strip()
            if result.get("error") or not text:
                continue  # 失败/空文本不入库（与单区域「成功才落库」同规则）
            try:
                record_id = self._screenshot_store.insert(
                    ts=int(time.time() * 1000),  # 13 位毫秒时间戳（与单区域一致）
                    ocr_text=text,
                    img_original=bytes(result.get("original_jpeg") or b""),
                    img_thumbnail=bytes(result.get("thumb_jpeg") or b""),
                )
            except Exception as exc:  # 防御：单条入库异常不影响其余区域
                logger.warning("批量截图记录入库异常（跳过该区域）：%s", exc)
                continue
            if record_id is None:
                logger.warning("批量截图记录入库失败，仅保留正文显示")

    # -- 遥控器自动化（快捷菜单开关；提交走视觉链路不隐藏窗口；成功即落库） ------

    def _is_remote_auto_busy(self) -> bool:
        """自动化域忙碌查询（主线程）：远程域达到并发上限或抓屏时序进行中。

        不再合并文本翻译/识曲/对话等无关域（feat/api-concurrency）；
        ``_capture_in_progress`` 用于避开手动截图的隐藏周期。
        """
        lanes = getattr(self, "_lanes", None)
        capacity = max(1, int(getattr(self._config, "screenshot_api_concurrency", 1)))
        return bool(self._capture_in_progress) or (
            lanes is not None and lanes.in_flight(DOMAIN_REMOTE_AUTO) >= capacity
        )

    def _is_translation_busy(self) -> bool:
        """兼容别名（旧测试/旧接线）：等价于自动化域忙碌，不再全局互斥。"""
        return self._is_remote_auto_busy()

    def _display_remote_auto_text(self, text: str) -> None:
        """自动化缓存命中直接上屏（主线程，控制器回调；不发 API）。"""
        lanes = getattr(self, "_lanes", None)
        ticket = lanes.latest(DOMAIN_REMOTE_AUTO) if lanes is not None else 0
        display_api_text(
            self,
            DOMAIN_REMOTE_AUTO,
            ticket,
            int(getattr(self, "_content_epoch", 0)),
            text + "\n",
            "翻译完成",
        )

    def _display_remote_auto_batch(self, segments, first: bool) -> None:
        """自动化多瞄准器 wave 汇总上屏（主线程，控制器回调；不发 API）。

        阶段一保持 wave 语义但经上屏队列：按轮累积结果并整帧入队（队列按
        域合并，后到帧携带完整累积列表）；标题在 wave 收拢时由控制器经 notify
        统一置「翻译完成」。
        """
        if not segments:
            return
        if first or not hasattr(self, "_remote_auto_wave_segments"):
            self._remote_auto_wave_segments = []
        self._remote_auto_wave_segments.extend(segments)
        lanes = getattr(self, "_lanes", None)
        ticket = lanes.latest(DOMAIN_REMOTE_AUTO) if lanes is not None else 0
        display_api_segments(
            self,
            DOMAIN_REMOTE_AUTO,
            ticket,
            int(getattr(self, "_content_epoch", 0)),
            list(self._remote_auto_wave_segments),
            None,
        )

    def _submit_remote_auto_translation(self, window, image, signature: tuple[int, ...]) -> bool:
        """自动化截图翻译提交（主线程，控制器回调）。

        自动化域容量由 ``screenshot_api_concurrency`` 控制（单/多瞄准器同源），
        不阻塞也不被文本翻译/对话/识曲阻塞；不隐藏任何窗口（需求：防爆闪）。
        成功结果与手动同规则落库 screenshot.db；受理返回 True，域容量满
        返回 False（控制器保持变化状态等待恢复）。多瞄准器批量轮时消息附带
        region_index（收尾走 multi 分流：仅落库 + 回执，显示由控制器编排）。
        """
        if self._closed:
            return False
        if self._capture_in_progress:
            logger.info("抓屏时序进行中，拒绝自动化截图翻译提交")
            return False
        region_index = None
        if self._remote_automation.multi_active:
            region_index = self._remote_automation.region_index_for(window)
            if region_index is None:
                logger.warning("自动化批量区域无法路由（roster 已变化），拒绝提交")
                return False
        started = self._start_lane(DOMAIN_REMOTE_AUTO)
        if started is None:
            logger.info("自动化域容量已满，拒绝提交（控制器稍后重试）")
            return False
        ticket, stop = started
        epoch = self._content_epoch
        generation = self._remote_automation.generation
        seq = ticket.seq
        self._update_title("截图翻译中，翻译速度会更慢...")
        api_options = {  # 视觉链路基址/模型/密钥独立于文本链路（与手动同源）
            "base_url": self._config.api_base_url_vision or self._config.api_base_url,
            "timeout": self._config.api_timeout,
            "model": self._config.model_vision,
            "api_key": self._config.api_key_vision,
            "enable_thinking": self._config.enable_thinking,
            "reasoning_effort": self._config.reasoning_effort,
            **self._vision_prompt_options(),
        }
        thread = threading.Thread(
            target=self._remote_auto_worker,
            args=(
                ticket,
                epoch,
                generation,
                seq,
                image,
                signature,
                stop,
                api_options,
                region_index,
            ),
            name=f"remote-auto-translate-{seq}",
            daemon=True,
        )
        thread.start()
        return True

    def _remote_auto_worker(
        self,
        ticket,
        epoch: int,
        generation: int,
        seq: int,
        image,
        signature: tuple[int, ...],
        stop: threading.Event,
        api_options: dict,
        region_index: int | None = None,
    ) -> None:
        """后台线程：自动化截图的视觉链路（宽高比约束副本 → 压缩 → 识图翻译）。

        与手动 worker 的落库约定一致：仅成功（拿到译文且未中止）时生成
        原始抓屏与 ≤10w 像素缩略图的 JPEG 编码随结果回传（复用
        ``screenshot/processing`` 纯函数，主线程统一落库）；中止时也回传
        （携带 aborted 标记），保证控制器的在途标记一定被清除——否则自动
        化会永久停在「在途」态不再比较变化。
        """
        aborted = False
        text = None
        error = None
        original_jpeg = None
        thumb_jpeg = None
        try:
            ratio_image = constrain_aspect_ratio(image)
            api_image = scale_to_percent(ratio_image, self._config.screenshot_compress_percent)
            jpeg_base64 = encode_jpeg_base64(api_image)
            if stop.is_set():
                aborted = True
            else:
                # 带结果校验（与手动同源）：偶发「只识别不翻译」时强化指令重试一次
                text = translate_image_verified(jpeg_base64, abort_check=stop.is_set, **api_options)
                if stop.is_set():
                    aborted = True
                else:
                    # 仅成功才生成入库图像（失败/中止不浪费编码开销）；原图为
                    # 原始抓屏（与手动同规则），压缩副本只作 API 载荷不入库
                    thumbnail = make_thumbnail(image)
                    original_jpeg = encode_jpeg_bytes(image)
                    thumb_jpeg = encode_jpeg_bytes(thumbnail)
        except Exception as exc:  # 网络/协议/图像错误统一收敛为失败结果
            if stop.is_set():
                aborted = True
            else:
                error = str(exc)
                logger.debug("自动化截图翻译失败（seq=%d）：%s", seq, exc)
        self._queue.put(
            (
                "remote_auto_done",
                {
                    "ticket": ticket,
                    "epoch": epoch,
                    "generation": generation,
                    "seq": seq,
                    "signature": signature,
                    "text": text,
                    "aborted": aborted,
                    "error": error,
                    "original_jpeg": original_jpeg,
                    "thumb_jpeg": thumb_jpeg,
                    "region_index": region_index,
                },
            )
        )

    def _handle_remote_auto_done(self, item: dict) -> None:
        """主线程：自动化翻译结果收尾（显示 + 成功落库 + 缓存回填）。

        轮次 generation 不符的回执直接丢弃（不显示/不落库/不回调控制器）；
        中止回执必须回传控制器清除在途标记（否则自动化停在「在途」态
        不再比较变化）。中止/失败不回填缓存、不入库——仅成功（有效译文 +
        未中止 + 无异常）写 screenshot.db，与手动截图翻译同一落库规则。

        多瞄准器批量轮（消息携带 region_index）：显示由控制器 wave 编排，
        宿主仅按区域落库并带 region_index 回执。
        """
        ticket = item.get("ticket")
        generation = item.get("generation")
        seq = item.get("seq")
        region_index = item.get("region_index")
        aborted = bool(item.get("aborted"))
        text = str(item.get("text") or "").strip()
        record_id: int | None = None  # 成功落库的记录 id（持久化缓存溯源用）
        finish_lane = getattr(self, "_finish_lane", None)
        if finish_lane is not None and isinstance(ticket, LaneTicket):
            finish_lane(ticket)
        current = generation is None or generation == self._remote_automation.generation
        if not current:
            logger.info(
                "自动化结果所属轮次已过期（gen=%s，当前=%s），丢弃",
                generation,
                self._remote_automation.generation,
            )
            return
        if aborted:
            # 中止回执：清控制器在途标记（不显示、不落库、不污染缓存）
            logger.info("自动化截图翻译已中止（seq=%s），回传控制器清在途", seq)
            if region_index is not None:
                self._remote_automation.on_translation_result(
                    item.get("signature"), None, region_index=region_index
                )
            else:
                self._remote_automation.on_translation_result(item.get("signature"), None)
            return
        if region_index is not None:
            if text:
                record_id = self._store_remote_auto_record(item, text)
                display_text = text
                ok = True
            else:
                error = str(item.get("error") or "").strip()
                display_text = (
                    f"{BATCH_ERROR_PREFIX}{error}" if error else BATCH_EMPTY_TEXT_PLACEHOLDER
                )
                ok = False
                logger.warning("自动化批量区域翻译失败：%s", error or "返回空文本")
            # 在途回执无条件回传（含群组内失败）；显示由控制器整轮汇总编排
            self._remote_automation.on_translation_result(
                item.get("signature"),
                text if text else None,
                screenshot_id=record_id,
                region_index=region_index,
                display_text=display_text,
                ok=ok,
            )
            return
        epoch = int(item.get("epoch", getattr(self, "_content_epoch", 0)))
        display_current = epoch >= int(getattr(self, "_content_epoch", 0))
        if text:
            if display_current:
                display_api_text(
                    self,
                    DOMAIN_REMOTE_AUTO,
                    ticket if isinstance(ticket, LaneTicket) else int(seq or 0),
                    epoch,
                    text + "\n",
                    "翻译完成",
                )
                logger.info(
                    "自动化截图翻译完成（seq=%s，译文 %d 字），已进入上屏队列",
                    seq,
                    len(text),
                )
            else:
                logger.info(
                    "自动化截图翻译完成（seq=%s），内容世代已过期：仅落库/缓存不上屏",
                    seq,
                )
            record_id = self._store_remote_auto_record(item, text)
        else:
            logger.warning("自动化截图翻译失败：%s", item.get("error") or "返回空文本")
            if display_current:
                self._update_title("翻译失败")
        # 在途回执无条件回传（成功才回填缓存；中止/失败传 None 不污染缓存）；
        # record_id 随回执透传：持久化缓存条目用它溯源来源截图记录
        self._remote_automation.on_translation_result(
            item.get("signature"),
            text if text else None,
            screenshot_id=record_id if text else None,
        )

    def _store_remote_auto_record(self, item: dict, text: str) -> int | None:
        """自动化成功结果的入库门卫(主线程):默认不入库,开关放行时才写。

        ``remote_auto_store_enable``(默认 False)关闭时直接返回 None:
        原始图/缩略图不再写入 game_screenshot(历史行为切换:持久化缓存
        命中已可免 API,图片入库仅余库膨胀代价;签名缓存写入与译文上屏
        不受影响)。开关开启时字段规则与手动截图翻译一致:ts 为 13 位毫秒
        时间戳;img_original/img_thumbnail 为 worker 编码的原始抓屏与缩略
        图 JPEG bytes;译文存入 ``ocr_text``。store 不可用、开关关闭或写入
        失败一律降级为 None(仅上屏不入库):异常必须吞掉,保证在途回执
        一定送达控制器(否则自动化永久停在「在途」态不再比较变化)。返回
        记录 id(持久化缓存条目溯源用;降级时 None)。
        """
        if not self._config.remote_auto_store_enable:
            return None  # 默认不入库(历史行为切换);放行仅需置 true(热重载即时生效)
        if self._screenshot_store is None:
            return None  # 数据库不可用:仅显示不入库
        try:
            record_id = self._screenshot_store.insert(
                ts=int(time.time() * 1000),  # 13 位毫秒时间戳（与手动一致）
                ocr_text=text,
                img_original=bytes(item.get("original_jpeg") or b""),
                img_thumbnail=bytes(item.get("thumb_jpeg") or b""),
            )
        except Exception as exc:  # 防御：入库异常不得影响上屏与在途回执
            logger.warning("自动化截图记录入库异常，仅保留正文显示：%s", exc)
            return None
        if record_id is None:
            logger.warning("自动化截图记录入库失败，仅保留正文显示")
        return record_id

    # ---- 遥控器自动化持久化缓存（feat/remote-cache-persist；控制器回调，主线程） --

    def _lookup_persistent_cache(self, signature) -> str | None:
        """持久化缓存查询（控制器回调）：开关关闭或 store 不可用恒 None。

        返回 None 语义 = 未命中；任何异常在此吞噬（不得波及自动化 tick 主
        线程），存储层自身也按 sqlite 错误降级短路。
        """
        if not self._config.remote_cache_persist_enable or self._screenshot_store is None:
            return None
        try:
            return self._screenshot_store.lookup_signature(
                signature_to_bytes(signature), signature_means(signature)
            )
        except Exception as exc:  # 防御：缓存查询异常不得影响翻译主流程
            logger.warning("持久化缓存查询异常，按未命中处理：%s", exc)
            return None

    def _put_persistent_cache(self, signature, text, width, height, screenshot_id) -> None:
        """持久化缓存写入（控制器回执回调）：fire-and-forget，失败仅记日志。

        开关关闭或 store 不可用时直接跳过；容量上限每次从 config 读取
        （热重载即时生效）。
        """
        if not self._config.remote_cache_persist_enable or self._screenshot_store is None:
            return
        try:
            self._screenshot_store.put_signature(
                signature_to_bytes(signature),
                text,
                width,
                height,
                screenshot_id,
                capacity=self._config.remote_cache_db_size_count,
                means=signature_means(signature),
            )
        except Exception as exc:  # 防御：缓存写入异常不得影响翻译主流程
            logger.warning("持久化缓存写入异常（不影响翻译流程）：%s", exc)
