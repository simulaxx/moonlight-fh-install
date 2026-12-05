"""Команда `fh` в a-Shell.

    fh            открыть установщик
    fh refresh    продлить подпись Moonlight FH
    fh update     обновить сам установщик
    fh log        показать журнал
    fh --version

Установщик работает в окне a-Shell, где его запустили, и показывает
страницу во встроенном браузере этого окна (`internalbrowser`). a-Shell
живёт, только пока он на экране или пока играет его картинка в картинке
(сопряжение), поэтому Safari не подходит. В окне можно набрать `quit`,
`log` или `refresh`. `fh`, набранная в другом окне, находит запущенный
установщик и открывает его страницу там. `fh refresh` без открытого
установщика продлевает подпись прямо в терминале, если вход в Apple ID и
сопряжение уже сохранены."""

import math
import os
import queue
import socket
import sys
import textwrap
import threading
import time

from . import APP_NAME, COMMAND, VERSION, ashell, held, state
from .log import line as log

UPDATED = 75        # ответ main(), когда нужно перезапуститься в новую сборку

USAGE = """fh           открыть установщик
fh refresh   продлить подпись
fh update    обновить установщик
fh log       показать журнал
fh --version"""

BOLD, DIM, GREEN, RED, CYAN = "1", "2", "32", "31", "36"
# Не шире 34 символов: столько влезает на самом узком iPhone.
COLUMNS = 34


def say(text=""):
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


def style(code, text):
    return "\x1b[%sm%s\x1b[0m" % (code, text)


def lines(text, how=None):
    for line in textwrap.wrap(text, COLUMNS) or [""]:
        say(style(how, line) if how else line)


def read_line():
    """Строка из окна, None в конце ввода."""
    try:
        line = sys.stdin.readline()
    except (OSError, ValueError, KeyboardInterrupt):
        return None
    return line if line else None


def local_network_first():
    """Перед первым сопряжением: iOS разрешает a-Shell объявлять себя в
    локальной сети только после «Разрешить», а спрашивает, пока a-Shell на
    экране. Один mDNS-запрос на свой Wi-Fi-адрес вызывает этот вопрос сразу."""
    from .pairing import flow, netinfo
    if flow.load_record() is not None:
        return
    wifi = (netinfo.discover().get("wifi") or {}).get("addr")
    if not wifi:
        return
    if _ask_local_network(wifi):
        return
    say(style(BOLD + ";" + CYAN, "Локальная сеть"))
    lines("Для сопряжения нужен доступ к локальной сети. Нажмите «Разрешить» или включите его в Настройках › "
          "Конфиденциальность и безопасность › Локальная сеть.")
    say()
    say(style(BOLD, "Потом нажмите Return."))
    read_line()
    if _ask_local_network(wifi):
        log("pair: Local Network allowed")
    else:
        say(style(RED, "! Доступа всё ещё нет, сопряжение не получится."))
    say()


def _ask_local_network(addr):
    from .pairing import mdns
    question = mdns.header(0, flags=0, questions=1) + mdns.name("_remotepairing._tcp.local") + b"\x00\x0c\x00\x01"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.sendto(question, (addr, mdns.PORT))
        return True
    except OSError as e:
        log("pair: no Local Network access yet (%s)" % e)
        return False
    finally:
        s.close()


class Running:
    """Где отвечает установщик: "<порт> <ключ>" в ~/Documents/.moonlight-fh/running.
    Сохраняется между запусками, чтобы открытая страница нашла новый запуск."""

    def __init__(self, port, key):
        self.port, self.key = port, key

    @classmethod
    def load(cls):
        parts = state.read_text("running").split()
        try:
            return cls(int(parts[0]), parts[1]) if len(parts) == 2 and len(parts[1]) == 32 else None
        except ValueError:
            return None

    def save(self):
        try:
            state.write_private(state.path("running"), "%d %s" % (self.port, self.key))
        except OSError:
            pass

    def url(self):
        return "http://127.0.0.1:%d/%s/" % (self.port, self.key)

    def answers(self):
        return (self.ask("api/ping") or {}).get("mlfh") is True

    def ask(self, path, body=None, timeout=4):
        from . import http
        try:
            c = http.Client(timeout=timeout, fresh=True)
            r = c.post(self.url() + path, json=body) if body is not None else c.get(self.url() + path)
            return r.json() if r.ok else None
        except Exception:
            return None


def free_port(saved):
    """Свободный порт; прошлый, если он ещё свободен."""
    def taken(p):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", p))
            return False
        except OSError:
            return True
        finally:
            s.close()

    if saved and not taken(saved):
        return saved
    while True:
        p = 49200 + int.from_bytes(os.urandom(2), "big") % 12000
        if p != 62078 and not taken(p):
            return p


def show_page(url):
    if not ashell.show_page(url):
        say("Откройте этот адрес в браузере:")
        say(url)


def leave_group_folder():
    """Команда из Быстрых команд стартует в общей папке App Group. Уходим в
    Documents, где обычно стартует терминал."""
    try:
        if "/Shared/AppGroup/" in os.getcwd():
            os.chdir(os.path.dirname(state.home()))
    except OSError:
        pass


def main(argv, restarted=False, kept=None):
    os.makedirs(state.home(), exist_ok=True)
    leave_group_folder()
    command = argv[0] if argv else None
    if command in ("--version", "-V"):
        say("Установщик %s %s" % (APP_NAME, VERSION))
        return 0
    if command in ("-h", "--help", "help") or command not in (None, "update", "log", "refresh") or len(argv) > 1:
        say(USAGE)
        return 0 if command in ("-h", "--help", "help") else 2
    if command == "log":
        say(state.read_text("moonlight-fh.log").rstrip() or "Установщик ещё не запускался.")
        return 0
    running = Running.load()
    there = running if running and running.answers() else None
    if command == "refresh":
        return refresh_there(there) if there else refresh_here()
    if command == "update":
        if there:
            say(style(BOLD, "Установщик уже открыт: обновите его в настройках на странице."))
            show_page(there.url())
            return 0
        return update()
    if there and not restarted:
        say(style(BOLD, "Установщик уже открыт."))
        show_page(there.url())
        return 0
    return serve(running, restarted, {} if kept is None else kept)


def update():
    from . import update as updater
    try:
        version = updater.run(lambda step: say(step))
    except RuntimeError as e:
        say(style(RED, "! %s" % e))
        return 1
    if version is None:
        say("У вас последняя версия установщика (%s)." % VERSION)
    else:
        say(style(GREEN, "✓") + " " + style(BOLD, "Установщик обновлён до %s." % version))
        say("Наберите %s, чтобы открыть его." % COMMAND)
    return 0


FAILING = "Не удалось продлить"


def one_line(text):
    return " ".join(str(text).split())


def follow(snapshot, on_question):
    """Следит за продлением до конца и пишет итог одной строкой (Быстрые
    команды получают вывод команды). 0, если всё прошло."""
    lost, seen, asked = 0, None, None
    started = False
    while True:
        time.sleep(0.5)
        s = snapshot()
        if s is None:
            lost += 1
            if lost == 20:
                say("%s: установщик перестал отвечать." % FAILING)
                return 1
            continue
        lost = 0
        q = s.get("question")
        if q and q.get("id") != seen:
            seen = q.get("id")
            asked = on_question(q) or asked
        r = s.get("run") or {}
        if r.get("running"):
            started = True
            continue
        if not started and r.get("kind") != "refresh":
            continue
        if asked:
            say("%s: нужен ответ на странице (%s). Наберите %s и нажмите «Продлить»." % (FAILING, asked, COMMAND))
            return 1
        if r.get("error"):
            say("%s: %s" % (FAILING, one_line(r["error"])))
            return 1
        if r.get("done"):
            days = days_left((r["done"] or {}).get("expires") or 0)
            say("Подпись продлена%s." % (", осталось дней: %d" % days if days is not None else ""))
            return 0


def days_left(expires, now=None):
    if not expires:
        return None
    left = expires - (now or time.time())
    return max(0, math.ceil(left / 86400))


def refresh_there(running):
    """`fh refresh`, когда установщик открыт в другом окне: продлевает он,
    вопросы показываются на его странице."""
    reply = running.ask("api/action", {"action": "refresh"}, timeout=8)
    if not reply or reply.get("ok") is not True:
        say("%s: %s" % (FAILING, one_line((reply or {}).get("message") or "установщик не ответил.")))
        return 1
    return follow(lambda: running.ask("api/state", timeout=8), lambda q: show_page(running.url()))


def refresh_here():
    """`fh refresh` без открытой страницы. Если понадобится вход или
    сопряжение, отвечаем «Отмена» и говорим об этом."""
    from . import app as app_mod
    log("%s refreshing without the page" % VERSION)
    held.start()
    app = app_mod.App()
    try:
        app.start("refresh", lambda: app.refresh_run(False))

        def cancel(q):
            app.answer(q.get("id"), None)
            return q.get("title") or "вопрос"

        return follow(app.snapshot, cancel)
    except app_mod.Failure as e:
        say("%s: %s" % (FAILING, e))
        return 1
    finally:
        app.drop_session()
        held.stop()


def read_lines(typed):
    while True:
        line = read_line()
        typed.put(line)
        if line is None:
            return


def serve(saved, restarted, kept):
    """Раздаёт страницу, пока установщик не закроют (кнопка на странице,
    quit или Ctrl-C в окне) или не обновят (тогда ответ UPDATED). Читатель
    строк окна один на все сборки (launcher.py)."""
    from . import app as app_mod
    from . import web
    if not restarted:
        say(style(BOLD, "Установщик %s %s" % (APP_NAME, VERSION)))
        say()
        local_network_first()
    port = free_port(saved.port if saved else None)
    running = Running(port, saved.key if saved else os.urandom(16).hex())
    held.start()
    app = app_mod.App()
    events = queue.Queue()
    app.on_updated = lambda: events.put("updated")
    server = web.Web(app, port, running.key, lambda: events.put("quit"))
    try:
        server.start()
    except OSError as e:
        say("Не удалось открыть страницу на порту %d: %s" % (port, e))
        return 1
    running.save()
    threading.Thread(target=server.watch, daemon=True, name="watch").start()
    log("%s %s on port %d" % (VERSION, "started again" if restarted else "starting", port))
    app.check_release()
    if not restarted:
        show_page(running.url())
        say(style(GREEN, "▶") + " " + style(BOLD, "Установщик работает в этом окне."))
        say(style(DIM, "quit закрыть, log журнал,"))
        say(style(DIM, "refresh продлить подпись."))

    typed = kept.get("lines")
    if typed is None:
        typed = kept["lines"] = queue.Queue()
        threading.Thread(target=read_lines, args=(typed,), daemon=True, name="stdin").start()
    try:
        while True:
            try:
                event = events.get(timeout=0.3)
                break
            except queue.Empty:
                pass
            try:
                line = typed.get_nowait()
            except queue.Empty:
                continue
            if line is None or not line.strip():
                continue
            word = line.strip()
            if word in ("q", "quit", "exit"):
                event = "quit"
                break
            if word in ("log", "fh log"):
                say(state.read_text("moonlight-fh.log").rstrip())
            elif word in ("refresh", "fh refresh"):
                try:
                    app.start_refresh()
                except app_mod.Failure as e:
                    say("%s: %s" % (FAILING, e))
                    continue
                threading.Thread(target=follow, args=(app.snapshot, lambda q: show_page(running.url())),
                                 daemon=True, name="refresh").start()
            else:
                lines("Здесь работает установщик: quit закрывает его, log показывает журнал, refresh продлевает "
                      "подпись.")
    except KeyboardInterrupt:
        event = "quit"
    server.stop()
    app.drop_session()
    held.stop()
    if event == "updated":
        say(style(GREEN, "✓") + " Установщик обновлён, запускаем.")
        return UPDATED
    log("quit")
    say("Установщик закрыт. Наберите %s, чтобы открыть снова." % COMMAND)
    return 0
