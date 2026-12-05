#!/bin/sh
# Установщик Moonlight FH для a-Shell и a-Shell mini (App Store). Вставьте в
# a-Shell и нажмите Return:
#   curl -fsSL https://raw.githubusercontent.com/simulaxx/moonlight-fh-install/main/install.sh | sh
#
# Скрипт скачивает bin/mlfh.zip, сверяет его с SHA256 ниже, кладёт в
# Documents/.moonlight-fh/app, а команду fh в Documents/bin, где a-Shell
# ищет команды. Потом запускает установщик. Повторный запуск обновляет его.
#
# sh в a-Shell без -c это dash, поэтому тут нет exit (он может закрыть окно
# a-Shell), нет cd (терминал останется в чужой папке) и нет python3 -c
# (a-Shell заново склеивает и режет аргументы). Если raw.githubusercontent.com
# закрыт, тот же файл берётся с jsDelivr; каждую копию Python сверяет по
# SHA256 до того, как из неё что-то запустится. MLFH_NO_START=1 ставит без
# запуска. Вне a-Shell скрипт ничего не ставит и говорит, где его запускать.
SHA256=7d954274d8633fa7228d6f76fca709f0cdf4a01c24a6d35430be1b853900bd9f
VERSION=1.0.0
BRANCH=main
FILE=bin/mlfh.zip
BASES="${MLFH_BASE:-https://raw.githubusercontent.com/simulaxx/moonlight-fh-install/$BRANCH https://cdn.jsdelivr.net/gh/simulaxx/moonlight-fh-install@$BRANCH https://fastly.jsdelivr.net/gh/simulaxx/moonlight-fh-install@$BRANCH https://gcore.jsdelivr.net/gh/simulaxx/moonlight-fh-install@$BRANCH}"

DOCS="$HOME/Documents"
WORK="$DOCS/.moonlight-fh/install"
ok=1
installed=0
if [ "$TERM_PROGRAM" != "a-Shell" ]; then
  echo "Установщик Moonlight FH работает в a-Shell"
  echo "или a-Shell mini (бесплатно в App Store)."
  echo "Откройте одно из них и вставьте строку там:"
  echo "  curl -fsSL https://raw.githubusercontent.com/simulaxx/moonlight-fh-install/main/install.sh | sh"
  ok=0
fi
if [ "$ok" = 1 ]; then
  rm -rf "$WORK"
  if ! mkdir -p "$WORK" "$DOCS/bin" 2>/dev/null; then
    echo "Нет записи в $DOCS."
    ok=0
  fi
fi
if [ "$ok" = 1 ]; then
  # check.py сверяет SHA-256 и ставит сборку. Пишем его через printf:
  # heredoc через cat в a-Shell читал терминал, и строка зависала.
  printf '%s\n' \
    'import hashlib' \
    'import sys' \
    '' \
    'path, want, done, base = sys.argv[1:5]' \
    'host = base.split("://")[-1].split("/")[0]' \
    'try:' \
    '    with open(path, "rb") as f:' \
    '        data = f.read()' \
    'except OSError:' \
    '    data = b""' \
    'if not data:' \
    '    print("%s не ответил, пробуем следующий." % host)' \
    'elif hashlib.sha256(data).hexdigest() != want:' \
    '    print("Копия с %s не совпала по SHA-256, пробуем следующий." % host)' \
    'else:' \
    '    for name in [m for m in sys.modules if m == "mlfh" or m.startswith("mlfh.")]:' \
    '        del sys.modules[name]' \
    '    sys.path.insert(0, path)' \
    '    from mlfh import update' \
    '    version = update.place(path, want)' \
    '    with open(done, "w") as f:' \
    '        f.write(version)' \
    '    print("Установщик %s готов." % version)' \
    > "$WORK/check.py"
  echo "Скачиваем установщик Moonlight FH $VERSION..."
  for base in $BASES; do
    if [ ! -f "$WORK/done" ]; then
      rm -f "$WORK/mlfh.zip"
      curl -fsSL --connect-timeout 20 -o "$WORK/mlfh.zip" "$base/$FILE"
      python3 "$WORK/check.py" "$WORK/mlfh.zip" "$SHA256" "$WORK/done" "$base"
    fi
  done
  if [ -f "$WORK/done" ]; then
    installed=1
    echo "В следующий раз просто наберите fh."
    echo "Продлить подпись: fh refresh."
    echo ""
  else
    echo "Не удалось скачать установщик."
    echo "Проверьте интернет, подождите пару"
    echo "минут и вставьте строку ещё раз."
  fi
  rm -rf "$WORK"
fi
if [ "$installed" = 1 ] && [ -z "$MLFH_NO_START" ]; then
  python3 "$DOCS/bin/fh"
fi
