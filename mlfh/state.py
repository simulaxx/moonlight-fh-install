"""Где лежат файлы установщика и как пишутся секреты.

$HOME в a-Shell не записывается, Documents записывается. Всё хранится в
~/Documents/.moonlight-fh, Файлы эту папку не показывают."""

import os


def home():
    """`$MLFH_HOME`, иначе ~/Documents/.moonlight-fh (a-Shell), иначе ~/.moonlight-fh."""
    if os.environ.get("MLFH_HOME"):
        return os.environ["MLFH_HOME"]
    base = os.path.expanduser("~")
    docs = os.path.join(base, "Documents")
    return os.path.join(docs if os.path.isdir(docs) else base, ".moonlight-fh")


def path(name):
    return os.path.join(home(), name)

def remove_tree(path):
    """Удаляет папку целиком, по одному имени. shutil.rmtree в a-Shell зависал
    и останавливал всю программу (BariStore 1.2.4-alpha.1): только он здесь
    вызывает openat, unlinkat и fdopendir.
    """
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files + dirs:
            p = os.path.join(root, name)
            try:
                if name in dirs and not os.path.islink(p):
                    os.rmdir(p)
                else:
                    os.remove(p)
            except OSError:
                pass
    try:
        os.rmdir(path)
    except OSError:
        pass

def write_private(target, data):
    """Пишет `data` целиком или никак (записи сопряжения, сессии, ключи): сначала
    в соседний файл, потом на место. Читать может только этот пользователь.
    """
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    tmp = target + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data if isinstance(data, (bytes, bytearray)) else data.encode())
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, target)

def read_text(name, default=""):
    try:
        with open(path(name), encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return default
