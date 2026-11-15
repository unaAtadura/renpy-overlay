"""sync_clock 纯函数单测（离线；不依赖 av/SDL/Qt）。"""

from renpy_overlay.video.clip.player import sync_clock as sc


class TestStreamFps:
    def test_average_rate_priority(self):
        class S:
            average_rate = 24.0
            guessed_rate = 30.0

        assert sc.stream_fps(S()) == 24.0

    def test_guessed_rate_fallback(self):
        class S:
            average_rate = None
            guessed_rate = 25.0

        assert sc.stream_fps(S()) == 25.0

    def test_invalid_falls_back_to_default(self):
        class S:
            average_rate = 0.0
            guessed_rate = -1.0

        assert sc.stream_fps(S()) == sc.DEFAULT_FPS

    def test_non_numeric_falls_back(self):
        class S:
            average_rate = "bad"

        assert sc.stream_fps(S()) == sc.DEFAULT_FPS


class TestMediaDuration:
    def test_stream_time_base_priority(self):
        class S:
            duration = 2500  # 时基单位
            time_base = 0.001  # → 2.5s

        assert sc.media_duration_ms(S(), 9_000_000) == 2500

    def test_container_duration_fallback(self):
        assert sc.media_duration_ms(type("S", (), {"duration": None})(), 9_000_000) == 9000

    def test_missing_returns_negative(self):
        assert sc.media_duration_ms(type("S", (), {"duration": None})(), None) == -1


class TestFrameTime:
    def test_time_seconds_to_ms(self):
        assert sc.frame_time_ms(type("F", (), {"time": 1.5})()) == 1500

    def test_none_time_clamps_zero(self):
        assert sc.frame_time_ms(type("F", (), {"time": None})()) == 0

    def test_negative_time_clamps_zero(self):
        assert sc.frame_time_ms(type("F", (), {"time": -0.2})()) == 0


class TestPacing:
    def test_pace_wait_before_due(self):
        # due = 帧 pts - 提前量 - 时钟；未到期返回剩余等待
        assert sc.pace_wait_ms(1100, 990) == 100

    def test_pace_wait_due_now(self):
        assert sc.pace_wait_ms(1000, 1000) == 0

    def test_pace_wait_late(self):
        assert sc.pace_wait_ms(1000, 1100) <= 0

    def test_pace_wait_capped(self):
        assert sc.pace_wait_ms(10_000, 0) == sc.MAX_PACE_WAIT_MS

    def test_should_drop_within_lag(self):
        assert not sc.should_drop(1000, 1020, max_lag_ms=sc.DROP_LAG_MS)

    def test_should_drop_beyond_lag(self):
        assert sc.should_drop(1000, 1000 + sc.DROP_LAG_MS + 1)

    def test_wall_clock_monotonic(self):
        assert sc.wall_clock_ms(500, 100.0, 250.0) == 650
        assert sc.wall_clock_ms(500, 100.0, 50.0) == 500  # 时钟回拨钳零推进


class TestRendererClock:
    """渲染主时钟回退基线选择（音频断供致基准失效时的墙钟策略）。

    回归背景：旧实现回退 play 时刻基准——断供期墙钟迅速超前帧 pts，
    渲染持续弃帧（画面冻结）；跟随最后上屏帧后回退期按实际进度节流。
    """

    def test_audio_clock_priority(self):
        assert sc.renderer_clock_ms(1234.0, 5000, 1000.0, 0, 0.0, 2000.0) == 1234

    def test_fallback_follows_last_presented_frame(self):
        # 时钟失效：墙钟 = 最后上屏帧 pts + 距上屏的流逝
        assert sc.renderer_clock_ms(None, 5000, 1000.0, 0, 0.0, 1041.5) == 5041

    def test_fallback_before_first_present_uses_play_base(self):
        # 首帧未上屏：保持 play 基准（初始回退形态）
        assert sc.renderer_clock_ms(None, None, 0.0, 250, 200.0, 250.0) == 300

    def test_following_baseline_never_runs_ahead(self):
        # 断供 10s：跟随基线推进 1s（实际渲染进度），而非 play 基准的 10s
        assert sc.renderer_clock_ms(None, 1000, 10_000.0, 0, 0.0, 20_000.0) == 11_000

    def test_zero_present_wall_falls_back_to_play_base(self):
        # 上屏时刻未记录（0 初始值）：不可作为基线，退 play 基准
        assert sc.renderer_clock_ms(None, 5000, 0.0, 100, 0.0, 150.0) == 250
