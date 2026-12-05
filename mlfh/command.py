#!/usr/bin/env python3
"""Команда `fh`. Строка установки кладёт этот файл в
~/Documents/bin/fh: там a-Shell ищет команды. Файл запускает
сборку, которую называет ~/Documents/.moonlight-fh/app/current."""

import os
import sys

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".moonlight-fh", "app")
LINE = "curl -fsSL https://raw.githubusercontent.com/simulaxx/moonlight-fh-install/main/install.sh | sh"


def build():
    """Zip установленной сборки или пустая строка."""
    try:
        with open(os.path.join(APP, "current"), encoding="utf-8") as f:
            name = f.read().strip()
    except OSError:
        return ""
    path = os.path.join(APP, name)
    return path if name.startswith("mlfh-") and os.path.isfile(path) else ""


if not build():
    print("Установщик Moonlight FH повреждён. Вставьте строку установки ещё раз:")
    print(LINE)
    sys.exit(1)
sys.path.insert(0, build())
from mlfh import launcher  # noqa: E402

sys.exit(launcher.run(sys.argv[1:], build))
