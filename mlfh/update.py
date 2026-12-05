"""`fh update` и кнопка в настройках: сборка установщика, которую несёт
install.sh в ветке main (SHA-256 в install.sh), скачивается оттуда же,
откуда её берёт install.sh, проверяется и кладётся рядом с текущей; потом
`current` начинает называть её. Команда `fh` запускает сборку из
`current` (command.py), открытый установщик перезапускается в неё
(main.py).

Сборка лежит как ~/Documents/.moonlight-fh/app/mlfh-<SHA-256>.zip: новая
сборка всегда новый файл, а не тот, что Python держит открытым."""

import hashlib
import os
import re
import zipfile

from . import BRANCH, COMMAND, REPOSITORY, VERSION, http, release, state
from .log import line as log


def bases():
    """Откуда брать install.sh и сборку: сначала raw.githubusercontent.com,
    потом jsDelivr, как в install.sh ($MLFH_BASE для тестового сервера)."""
    if os.environ.get("MLFH_BASE"):
        return os.environ["MLFH_BASE"].split()
    return ["https://raw.githubusercontent.com/%s/%s" % (REPOSITORY, BRANCH)] + [
        "https://%s.jsdelivr.net/gh/%s@%s" % (host, REPOSITORY, BRANCH) for host in ("cdn", "fastly", "gcore")]


def app_dir():
    return state.path("app")


def current():
    """Сборка, которую запускает команда `fh`, или None."""
    name = state.read_text(os.path.join("app", "current")).strip()
    return os.path.join(app_dir(), name) if name.startswith("mlfh-") and name.endswith(".zip") else None


def published_sha256(install_sh):
    """SHA-256 из install.sh."""
    m = re.search(r"^SHA256=([0-9a-fA-F]{64})\s*$", install_sh, re.M)
    return m.group(1).lower() if m else None


def version_in(zip_path):
    """Версия сборки из её __init__.py."""
    try:
        with zipfile.ZipFile(zip_path) as z:
            text = z.read("mlfh/__init__.py").decode("utf-8")
    except (OSError, KeyError, zipfile.BadZipFile, UnicodeDecodeError):
        return None
    m = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    return m.group(1) if m else None


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            piece = f.read(1 << 20)
            if not piece:
                return digest.hexdigest()
            digest.update(piece)


def command_path():
    """Команда `fh` там, куда её кладёт install.sh (a-Shell ищет команды в
    ~/Documents/bin)."""
    return os.path.join(os.path.dirname(state.home()), "bin", COMMAND)


def place(zip_path, sha256):
    """Кладёт проверенную сборку на место: app/mlfh-<SHA-256>.zip, команда
    из неё, `current` с её именем, старые сборки удаляются. Возвращает версию."""
    version = version_in(zip_path)
    if not version:
        raise RuntimeError("в загрузке нет установщика")
    os.makedirs(app_dir(), exist_ok=True)
    name = "mlfh-%s.zip" % sha256[:16]
    target = os.path.join(app_dir(), name)
    if os.path.realpath(zip_path) != os.path.realpath(target):
        with open(zip_path, "rb") as src:
            state.write_private(target, src.read())
    with zipfile.ZipFile(target) as z:
        command = z.read("mlfh/command.py")
    os.makedirs(os.path.dirname(command_path()), exist_ok=True)
    tmp = command_path() + ".new"
    with open(tmp, "wb") as f:
        f.write(command)
    os.chmod(tmp, 0o755)
    os.replace(tmp, command_path())
    state.write_private(os.path.join(app_dir(), "current"), name)
    for other in os.listdir(app_dir()):
        if other.startswith("mlfh-") and other.endswith(".zip") and other != name:
            try:
                os.remove(os.path.join(app_dir(), other))
            except OSError:
                pass
    return version


def run(progress):
    """Ставит опубликованную сборку вместо текущей. Возвращает её версию
    или None, если текущая и есть последняя."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if current() is None or os.path.realpath(here) != os.path.realpath(current()):
        raise RuntimeError("Установщик запущен из %s, а не из установки. Вставьте строку установки." % here)
    c = release.client(600)
    last = "никто не ответил"
    for base in bases():
        progress("Проверяем %s" % release.host_of(base))
        try:
            r = c.get(base + "/install.sh")
            script = r.text()
            if not r.ok:
                last = "%s ответил HTTP %d" % (release.host_of(base), r.status)
                continue
        except http.HttpError as e:
            last = str(e)
            continue
        want = published_sha256(script)
        if not want:
            last = "в install.sh нет SHA-256"
            continue
        if sha256_of(current()) == want:
            return None
        progress("Скачиваем установщик")
        part = os.path.join(app_dir(), "download.part")
        try:
            size, got = release.fetch(base + "/bin/mlfh.zip", part, lambda done, total: None)
        except release.ReleaseError as e:
            last = str(e)
            continue
        try:
            if got != want:
                last = "загрузка не совпала с SHA-256 из install.sh (копия ещё не обновилась)"
                continue
            version = place(part, got)
        finally:
            try:
                os.remove(part)
            except OSError:
                pass
        log("update: %s (%d KB) in place of %s" % (version, size // 1000, VERSION))
        return version
    raise RuntimeError("Не удалось обновить установщик (%s). Попробуйте через несколько минут." % last)
