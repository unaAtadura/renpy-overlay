"""双 exe 启动形态判定：控制台版与 nolog 静默版的唯一模式判定入口。

需求（双 exe 启动形态改造）：发布目录同时提供 ``renpy-overlay.exe``
（控制台可见 + 文件日志）与 ``renpy-overlay-nolog.exe``（无控制台 +
完全不产生日志文件）。模式判定与进程创建标志集中在本模块，避免在
cli / restart / GUI 代码中散落条件分支。

- 判定依据：frozen 态下自身可执行文件名 stem 以 ``-nolog`` 结尾。
  热重启经 ``restart.build_spawn_args`` 用 ``sys.executable`` 重建
  命令行，文件名天然透传，nolog 模式重启后不回退；不引入环境变量
  或配置文件承载模式；
- 源码态（uv run / python -m）恒为普通模式：开发与测试行为不变；
- 进程创建标志按形态分派：``DETACHED_PROCESS`` 会使 console 子系统
  的新进程不创建控制台，控制台版热重启改用 ``CREATE_NEW_CONSOLE``
  保持控制台可见；nolog 版为 GUI 子系统本无控制台，与源码态一起
  维持既有 ``DETACHED_PROCESS`` 分离语义。

纯函数、零项目内依赖：cli（日志开关）与 restart（创建标志）均可
安全依赖，不引入反向引用环。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

#: nolog 版可执行文件名 stem 后缀（大小写不敏感）
NOLOG_SUFFIX = "-nolog"


def is_nolog_mode(frozen: bool | None = None, executable: str | None = None) -> bool:
    """当前进程是否为 nolog 静默模式（纯函数；缺省参数读当前进程）。

    frozen 态且自身可执行文件名 stem 以 :data:`NOLOG_SUFFIX` 结尾才
    判定为 nolog；源码态恒为 False（开发/测试默认普通模式）。
    """
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return False
    stem = Path(executable if executable is not None else sys.executable).stem
    return stem.lower().endswith(NOLOG_SUFFIX)


def spawn_creation_flags(
    frozen: bool | None = None,
    executable: str | None = None,
    platform: str | None = None,
) -> int:
    """重启拉起新实例的进程创建标志（纯函数；缺省参数读当前进程）。

    - frozen 控制台版：``CREATE_NEW_CONSOLE``——保持重启后控制台可见；
    - frozen nolog 版（GUI 子系统）与源码态：``DETACHED_PROCESS``——
      维持既有分离语义；
    - 非 Windows：0（分离标志仅 Windows 有效）。
    """
    if platform is None:
        platform = sys.platform
    if platform != "win32":
        return 0
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen and not is_nolog_mode(frozen=True, executable=executable):
        return subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NEW_CONSOLE
    return subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
