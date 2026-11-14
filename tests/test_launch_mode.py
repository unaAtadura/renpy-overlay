"""launch_mode 离线测试：双 exe 模式判定与进程创建标志（纯函数，参数注入）。

双 exe 启动形态改造的判定逻辑防回归：
- ``is_nolog_mode``：仅 frozen 且 exe 名 stem 以 ``-nolog`` 结尾才判定
  （大小写不敏感）；源码态恒为普通模式；
- ``spawn_creation_flags``：frozen 控制台版 CREATE_NEW_CONSOLE（保持
  重启后控制台可见）、frozen nolog 版与源码态 DETACHED_PROCESS、
  非 Windows 平台 0。
"""

from __future__ import annotations

import subprocess

from renpy_overlay import launch_mode


def test_nolog_mode_requires_frozen_and_suffix():
    """frozen 且 exe 名以 -nolog 结尾才判定为 nolog。"""
    assert (
        launch_mode.is_nolog_mode(frozen=True, executable=r"C:\app\renpy-overlay-nolog.exe") is True
    )


def test_console_exe_is_not_nolog():
    """控制台版 exe 名不含 -nolog 后缀：普通模式。"""
    assert launch_mode.is_nolog_mode(frozen=True, executable=r"C:\app\renpy-overlay.exe") is False


def test_source_mode_is_never_nolog():
    """源码态（frozen=False）任意 exe 名都不是 nolog（开发态默认普通模式）。"""
    assert (
        launch_mode.is_nolog_mode(frozen=False, executable=r"C:\venv\renpy-overlay-nolog.exe")
        is False
    )


def test_stem_matching_case_insensitive():
    """后缀匹配大小写不敏感（覆盖大写 exe 名）。"""
    assert launch_mode.is_nolog_mode(frozen=True, executable=r"C:\APP\RENPY-OVERLAY-NOLOG.EXE")


def test_suffix_must_be_at_stem_end():
    """-nolog 必须位于 stem 末尾：中间出现不判为 nolog。"""
    assert (
        launch_mode.is_nolog_mode(frozen=True, executable=r"C:\app\renpy-overlay-nolog-old.exe")
        is False
    )


def test_flags_frozen_console_uses_new_console():
    """frozen 控制台版：CREATE_NEW_CONSOLE 保持重启后控制台可见。"""
    flags = launch_mode.spawn_creation_flags(
        frozen=True, executable=r"C:\app\renpy-overlay.exe", platform="win32"
    )
    if subprocess.CREATE_NEW_PROCESS_GROUP:  # Windows 平台断言控制台标志
        assert flags == subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NEW_CONSOLE


def test_flags_frozen_nolog_keeps_detached():
    """frozen nolog 版：GUI 子系统本无控制台，维持 DETACHED 分离语义。"""
    flags = launch_mode.spawn_creation_flags(
        frozen=True, executable=r"C:\app\renpy-overlay-nolog.exe", platform="win32"
    )
    if subprocess.CREATE_NEW_PROCESS_GROUP:  # Windows 平台断言分离标志
        assert flags == subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS


def test_flags_source_mode_keeps_detached():
    """源码态：保持既有 DETACHED 行为不变。"""
    flags = launch_mode.spawn_creation_flags(
        frozen=False, executable=r"C:\venv\python.exe", platform="win32"
    )
    if subprocess.CREATE_NEW_PROCESS_GROUP:  # Windows 平台断言分离标志
        assert flags == subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS


def test_flags_non_windows_is_zero():
    """非 Windows 平台：分离标志无效，返回 0。"""
    assert (
        launch_mode.spawn_creation_flags(
            frozen=True, executable=r"C:\app\renpy-overlay.exe", platform="linux"
        )
        == 0
    )
