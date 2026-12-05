"""Страница установщика в браузере a-Shell. Установщик раздаёт её на
loopback этого iPhone и сам открывает (main.py).

Страница читает состояние (`api/state`), шлёт нажатия (`api/action`) и
читает журнал (`api/log`). Как страница защищена (так же, как в siboot):

* Каждый путь начинается со 128 случайных бит. Любое приложение и сайт в
  Safari могут достучаться до loopback, но ключ угадать не могут.
* Слушаем только 127.0.0.1, заголовок Host должен называть loopback и этот
  порт, так что DNS rebinding не пройдёт.
* POST принимается только со своего origin и только в JSON, форма с
  чужого сайта действие не отправит.
* Скрипты грузятся только со страницы, встроить её в чужой фрейм нельзя,
  referrer не отправляется.
* Введённое (пароль Apple ID, код) уходит только в вопрос, который его
  ждал, и в состояние не попадает.

Когда iOS забирает сокеты у приостановленного a-Shell, слушатель
создаётся заново на том же порту (`Web.watch`, как в BariStore)."""

import json
import pkgutil
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import app as app_mod
from . import state
from .log import line as log

CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "img-src 'self' data:; media-src 'self' blob: mediastream:; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
HEAD_WAIT = 15
BODY_WAIT = 60
ASSETS = ("icon",)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # Браузер a-Shell бросает ненужный запрос, когда уходит в фон: это не ошибка.
        import sys
        e = sys.exc_info()[1]
        if not isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout,
                              TimeoutError)):
            log("web: %s" % e)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"       # каждый ответ закрывает соединение
    timeout = HEAD_WAIT

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body=b"", kind="text/plain", cache="no-store", extra=()):
        body = body.encode() if isinstance(body, str) else body
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout, TimeoutError):
            pass

    def _json(self, value):
        self._send(200, json.dumps(value), "application/json")

    def _ours(self):
        port = self.server.web.port
        return ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _route(self):
        """(путь, query) для запроса с ключом страницы, иначе None (ответ уже отправлен)."""
        web = self.server.web
        if (self.headers.get("Host") or "") not in self._ours():
            self._send(403)
            return None
        rest = self.path.lstrip("/")
        key, slash, route = rest.partition("/")
        if key != web.key:
            self._send(404)
            return None
        if not slash:
            # Адрес без последнего '/': ссылки страницы относительные.
            self._send(301, extra=[("Location", "/%s/" % web.key)])
            return None
        route, _, query = ("/" + route).partition("?")
        return route, query

    def _body(self, most):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = most + 1
        if n > most:
            self._send(413)
            return None
        self.connection.settimeout(BODY_WAIT)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        route, _ = r
        app = self.server.web.app
        if route == "/":
            return self._send(200, pkgutil.get_data(__package__, "web.html"), "text/html; charset=utf-8")
        if route.startswith("/assets/"):
            name = route[len("/assets/"):].removesuffix(".png")
            if name not in ASSETS:
                return self._send(404)
            return self._send(200, pkgutil.get_data(__package__, "assets/%s.png" % name), "image/png",
                              "private, max-age=86400")
        if route == "/api/state":
            return self._json(app.snapshot())
        if route == "/api/ping":
            return self._json({"mlfh": True, "boot": app_mod.boot_id(), "busy": app.busy()})
        if route == "/api/log":
            text = state.read_text("moonlight-fh.log")
            return self._send(200, "".join(l + "\n" for l in text.splitlines()[-400:]), "text/plain; charset=utf-8")
        self._send(404)

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ["http://" + h for h in self._ours()]:
            return self._send(403)
        route, _ = r
        app = self.server.web.app
        if route == "/api/hidden":
            self._body(1 << 10)
            app.hidden_at = time.time()
            return self._send(204)
        if route == "/api/use":
            self._body(1 << 10)
            return self._json({})
        body = self._body(1 << 16)
        if body is None:
            return
        if route == "/api/action" and (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() == \
                "application/json":
            try:
                request = json.loads(body or b"null")
            except ValueError:
                request = None
            return self._json(action(app, request if isinstance(request, dict) else {}, self.server.web))
        self._send(404)


class Web:
    """Сервер страницы на 127.0.0.1:`port` под ключом `key`."""

    every, late = 3, 8      # проверка раз в 3 с; опоздание больше 8 с значит, что a-Shell стоял

    def __init__(self, app, port, key, on_quit):
        self.app, self.port, self.key, self.quit = app, port, key, on_quit
        self.server = None
        self.stopped = threading.Event()

    def start(self):
        """OSError, если порт занят."""
        self.server = Server(("127.0.0.1", self.port), Handler)
        self.server.web = self
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                         name="web").start()

    def stop(self):
        self.stopped.set()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()

    def answers(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=3) as s:
                s.sendall(("GET /%s/api/ping HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % (self.key, self.port)).encode())
                return s.recv(16).startswith(b"HTTP/1.0 200")
        except OSError:
            return False

    def watch(self):
        """Каждые 3 с стучится на свой адрес. Два промаха подряд, и слушатель
        создаётся заново: iOS забирает сокеты у приостановленного приложения.
        Паузы, пока a-Shell стоял, не считаются."""
        misses, last = 0, time.time()
        while not self.stopped.wait(self.every):
            if time.time() - last > self.late:
                misses = 0          # a-Shell стоял, считаем заново
            answered = self.answers()
            last = time.time()      # после проверки, чтобы зависшая проверка не считалась паузой
            if answered:
                misses = 0
                continue
            misses += 1
            log("web: the page's address didn't answer (%d)" % misses)
            if misses >= 2:
                log("web: making the page's listener again")
                try:
                    self.server.shutdown()
                    self.server.server_close()
                except OSError:
                    pass
                for _ in range(20):
                    try:
                        self.start()
                        break
                    except OSError:
                        time.sleep(0.5)
                misses = 0


def _s(r, k):
    v = r.get(k)
    return v if isinstance(v, str) else ""


def _index(r, k):
    v = r.get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def action(app, r, web):
    """Нажатие на странице. Долгая работа идёт задачей, страница следит за
    ней по состоянию."""
    a = _s(r, "action")
    if a not in ("answer", "check"):
        log("page: %s" % a)
    ok = {"ok": True}
    task = lambda tool, title, job: {"ok": True} if app.spawn_task(tool, title, job) else \
        {"ok": False, "message": app_mod.BUSY}
    try:
        if a == "install":
            app.start_install()
            return ok
        if a == "refresh":
            app.start_refresh()
            return ok
        if a == "cancel":
            app.cancel_run()
            return ok
        if a == "cancel_task":
            app.cancel_task()
            return ok
        if a == "dismiss":
            app.dismiss()
            return ok
        if a == "answer":
            return {"ok": app.answer(_index(r, "id") or 0, r.get("value"))}
        if a == "check":
            app.check_network()
            return ok
        if a == "release":
            app.check_release()
            return ok
        if a == "sign_out":
            app.sign_out()
            return ok
        if a == "forget_pairing":
            app.forget_pairing()
            return ok
        if a == "devmode_show":
            return task("settings", "Режим разработчика", lambda x: x.developer_mode())
        if a == "update":
            return task("settings", "Проверяем обновление установщика", lambda x: x.update_installer())
        if a == "quit":
            log("quit from the page")
            threading.Thread(target=lambda: (time.sleep(0.3), web.quit()), daemon=True).start()
            return ok
        return {"ok": False, "message": "Неизвестное действие «%s»." % a}
    except Exception as e:
        return {"ok": False, "message": app_mod.words(e)}
