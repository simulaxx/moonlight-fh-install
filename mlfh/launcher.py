"""Запускает `fh`, а после обновления установщика запускает его
заново в том же Python: старые модули выгружаются, новые импортируются из
новой сборки. `kept` переходит из сборки в сборку (читатель строк окна
должен быть один). `build()` отдаёт путь к zip установленной сборки или
None, когда код запущен из исходников."""

import sys


def run(argv, build=None):
    restarted, kept = False, {}
    while True:
        if build is not None:
            path = build()
            sys.path[:] = [p for p in sys.path if not (p.endswith(".zip") and "mlfh-" in p)]
            sys.path.insert(0, path)
        for name in [m for m in sys.modules if m == "mlfh" or m.startswith("mlfh.")]:
            del sys.modules[name]
        from mlfh import main
        code = main.main(argv, restarted, kept)
        if code != main.UPDATED:
            return code
        restarted = True
