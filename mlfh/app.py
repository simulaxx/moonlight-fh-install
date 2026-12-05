"""Состояние установщика, пока он работает: что показывает страница, ход
установки, одна задача за раз, вопросы игроку и сессии с iPhone и Apple.
Устроено как app.py в siboot и BariStore, но ставит только Moonlight FH.

Установка и продление идут в отдельном потоке. Остановить поток снаружи
Python не умеет, поэтому «Отмена» сразу закрывает ход на странице, а поток
выходит на следующем шаге, вопросе или куске загрузки."""

import os
import threading
import time
import traceback

from . import APP_BUNDLE_ID, APP_NAME, COMMAND, VERSION, ashell, held, http, install, release, state
from .apple import gsa, portal as portal_mod
from .device import services, session as session_mod, tcp, tls_psk, xpc
from .log import line as log
from .pairing import flow
from .sign import bundle

# Шаги на странице. Скачивание идёт первым, по обычной сети: LocalDevVPN
# включается после него, потому что iOS держит только один VPN.
STEPS = ("download", "network", "pair", "signin", "install", "finish")
TITLES = {"download": "Скачать Moonlight FH", "network": "Включить LocalDevVPN", "pair": "Сопряжение с iPhone",
          "signin": "Войти в Apple ID", "install": "Подписать и установить", "finish": "Готово"}
PENDING, ACTIVE, WAITING, DONE, FAILED = "pending", "active", "waiting", "done", "failed"

DEVMODE_OFF = "Режим разработчика выключен."
BUSY = "Установщик занят. Попробуйте, когда он закончит."
CANCELLED = "Отменено."


class Failure(Exception):
    """Конец задачи с текстом для страницы и, если есть, подсказкой
    ({title, steps, action: [надпись, действие] или None})."""

    def __init__(self, message, guide=None):
        super().__init__(message)
        self.guide = guide


class Cancelled(Failure):
    pass


class NotPairedYet(Exception):
    pass


def _bounded(f, secs, why):
    """f() в своём потоке, не дольше `secs` секунд: после фона туннель,
    который забрала iOS, может не ответить никогда."""
    out = {}

    def run():
        try:
            out["value"] = f()
        except BaseException as e:
            out["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(secs)
    if t.is_alive():
        raise session_mod.NoRoute(why)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def words(e):
    """Исключение словами. Неожиданное пишется в журнал с трассировкой."""
    known = (Failure, NotPairedYet, gsa.LoginError, portal_mod.PortalError, install.InstallError,
             release.ReleaseError, session_mod.OpenError, bundle.BundleError, services.ServiceError,
             tcp.TcpError, xpc.XpcError, tls_psk.TlsError, http.HttpError, RuntimeError, ValueError, OSError,
             TimeoutError)
    if isinstance(e, known):
        return str(e) or type(e).__name__
    log("crashed:\n%s" % "".join(traceback.format_exception(type(e), e, e.__traceback__)))
    return "Сбой установщика: %s: %s" % (type(e).__name__, e)


def is_cancel(text):
    return (text or "").endswith(CANCELLED) or (text or "").endswith("отменено.") or (text or "").endswith("отменён.")


BOOT = os.urandom(6).hex()


def boot_id():
    """Номер запуска: страница перезагружается, когда он меняется."""
    return BOOT


def steps():
    return [{"key": k, "title": TITLES[k], "state": PENDING} for k in STEPS]


def sign_failure(e):
    """Ошибка подписи с подсказкой, если она известна."""
    m = str(e).lower()
    if "app id" in m and ("все" in m or "all 10" in m or "no app id left" in m):
        guide = {"title": "Закончились App ID", "action": None, "steps": [
            "Бесплатный Apple ID даёт 10 App ID в неделю.", "Подождите, пока освободится старый, или войдите в другой Apple ID."]}
    elif "1102" in m:
        guide = {"title": "Apple не подписывает для этого Apple ID", "action": None, "steps": [
            "Сервисы разработчика недоступны для этого Apple ID.", "Войдите в другой Apple ID."]}
    elif "2160" in m:
        guide = {"title": "Подтвердите почту Apple ID", "action": None, "steps": [
            "Подтвердите почту на account.apple.com.", "Потом нажмите «Установить» ещё раз."]}
    elif "register this iphone" in m or "8220" in m or "не зарегистрировала" in m:
        guide = {"title": "Apple не зарегистрировала iPhone", "action": None, "steps": [
            "Команда может зарегистрировать 100 устройств в год.", "Попробуйте позже или войдите в другой Apple ID."]}
    else:
        guide = None
    return Failure(str(e), guide)


def saved_team():
    """Сохранённая команда: (id, имя, бесплатная или None)."""
    lines = [l.strip() for l in state.read_text("team").splitlines()]
    if not lines or not lines[0]:
        return None
    kind = lines[2] if len(lines) > 2 else ""
    return lines[0], lines[1] if len(lines) > 1 else "", True if kind == "free" else False if kind == "paid" else None


def ours():
    """Запись о Moonlight FH, поставленном этим установщиком, или None."""
    found = [e for e in install.installed() if e.original_id == APP_BUNDLE_ID]
    return max(found, key=lambda e: e.installed_at) if found else None


def what_to_do(entry, latest):
    """Что делает большая кнопка: install, update или refresh."""
    if entry is None:
        return "install"
    if latest and release.version_numbers(latest["version"]) > release.version_numbers(entry.version):
        return "update"
    return "refresh"


class App:
    def __init__(self):
        self.lock = threading.RLock()
        self.busy_lock = threading.Lock()
        self.session_lock = threading.Lock()
        self.apple_lock = threading.Lock()
        self.session = None
        self.apple_pair = None      # (GrandSlam, Account)
        self.answers = {}           # id вопроса -> [Event, ответ]
        self.job = 0
        self.current = None
        self.local = threading.local()
        self.hidden_at = 0.0
        self.on_updated = None
        self.i = {
            "device": {"paired": False, "name": "", "udid": "", "model": "", "ios": "", "devmode": None,
                       "vpn": None},
            "account": {"email": "", "team": "", "team_name": "", "free": None},
            "run": self._run(), "task": None, "question": None, "next_id": 0, "pairing": None,
            "latest": None, "latest_error": "", "checking": False,
        }
        record = flow.load_record()
        if record is not None:
            self.i["device"].update(paired=True, udid=record.peer.udid, name=record.peer.name,
                                    model=record.peer.model)
        account = gsa.Account.load()
        if account is not None:
            self.i["account"]["email"] = account.email
        team = saved_team()
        if team:
            self.i["account"].update(team=team[0], team_name=team[1], free=team[2])
        try:
            os.remove(install.signed_path())
        except OSError:
            pass

    @staticmethod
    def _run(kind="install"):
        return {"kind": kind, "running": False, "steps": steps(), "status": "", "progress": None, "error": "",
                "guide": None, "done": None}

    # ------------------------------------------------------------ страница

    def snapshot(self):
        entry = ours()
        with self.lock:
            i = self.i
            return {
                "version": VERSION, "app_name": ashell.app_name(), "command": COMMAND, "boot": boot_id(),
                "device": dict(i["device"]), "account": dict(i["account"]), "run": i["run"], "task": i["task"],
                "question": i["question"], "pairing": i["pairing"], "latest": i["latest"],
                "latest_error": i["latest_error"], "checking": i["checking"],
                "installed": entry.json() if entry else None, "kept": release.kept(),
                "next": what_to_do(entry, i["latest"]), "now": int(time.time()),
            }

    def check_release(self):
        """Спрашивает последний релиз в фоне."""
        with self.lock:
            if self.i["checking"]:
                return
            self.i["checking"] = True

        def run():
            try:
                found, error = release.latest().json(), ""
            except Exception as e:
                found, error = None, words(e)
            with self.lock:
                if found:
                    self.i["latest"] = found
                self.i["latest_error"] = error
                self.i["checking"] = False

        threading.Thread(target=run, daemon=True, name="release").start()

    # ------------------------------------------------------------ вопросы

    def ask(self, kind, title, message="", options=(), steps=(), notes=(), button="", email=""):
        """Показывает вопрос и ждёт ответа (None, если закрыли)."""
        event = threading.Event()
        with self.lock:
            if self.stopped():
                return None
            self.i["next_id"] += 1
            qid = self.i["next_id"]
            self.answers[qid] = [event, None]
            self.i["question"] = {"id": qid, "kind": kind, "title": title, "message": message,
                                  "options": list(options), "steps": list(steps), "notes": list(notes),
                                  "button": button, "email": email}
        event.wait()
        with self.lock:
            answer = self.answers.pop(qid, [None, None])[1]
            if self.i["question"] and self.i["question"]["id"] == qid:
                self.i["question"] = None
        return answer

    def answer(self, qid, value):
        with self.lock:
            slot = self.answers.get(qid)
            if slot is None:
                return False
            slot[1] = value
            slot[0].set()
            return True

    def _close_questions(self):
        with self.lock:
            for slot in self.answers.values():
                slot[1] = None
                slot[0].set()
            self.i["question"] = None

    def choose(self, title, message, options):
        v = self.ask("choice", title, message, options)
        return v if isinstance(v, str) else None

    def guide(self, title, steps, notes, button):
        return self.ask("guide", title, steps=steps, notes=notes, button=button) is True

    # ------------------------------------------------------------ задачи

    def busy(self):
        if self.busy_lock.acquire(blocking=False):
            self.busy_lock.release()
            return False
        return True

    def stopped(self):
        cancel = getattr(self.local, "cancel", None)
        return cancel is not None and cancel.is_set()

    def check_cancel(self):
        if self.stopped():
            raise Cancelled(CANCELLED)

    def show(self, text):
        with self.lock:
            if self.i["run"]["running"]:
                self.i["run"].update(status=text, progress=None)
            elif self.i["task"] is not None:
                self.i["task"].update(status=text, progress=None)

    def status(self, text):
        self.check_cancel()
        self.show(text)

    def progress(self, text, pct):
        self.check_cancel()
        with self.lock:
            target = self.i["run"] if self.i["run"]["running"] else self.i["task"]
            if target is not None:
                target.update(status=text, progress=min(int(pct), 100))

    def _start(self):
        if not self.busy_lock.acquire(blocking=False):
            return None
        with self.lock:
            self.job += 1
            self.current = threading.Event()
            return self.job, self.current

    def spawn_task(self, tool, title, job):
        """`job(app)` как единственная задача. False, если установщик занят."""
        started_job = self._start()
        if started_job is None:
            return False
        number, cancel = started_job
        with self.lock:
            self.i["task"] = {"tool": tool, "title": title, "status": "", "progress": None, "running": True,
                              "error": "", "result": ""}

        def run():
            started = time.time()
            self.local.cancel = cancel
            try:
                log("task: %s" % title)
                result, error = self._call(job)
                hold = held.last()
                if error and hold and hold.at > started:
                    error = "%s iOS приостанавливала %s на %d с. %s" % (error, ashell.app_name(), hold.secs, held.WHY)
                with self.lock:
                    if self.job != number or cancel.is_set():
                        return
                    t = self.i["task"] or {}
                    t.update(running=False, progress=None)
                    if error is None:
                        log("task: done: %s" % (result or ""))
                        t["result"] = result or ""
                    else:
                        log("task: failed: %s" % error)
                        t["error"] = error
                    self.i["task"] = t
            finally:
                self.busy_lock.release()

        threading.Thread(target=run, daemon=True, name="task").start()
        return True

    def _call(self, job):
        try:
            return job(self), None
        except Exception as e:
            return None, words(e)

    def cancel_task(self):
        with self.lock:
            t = self.i["task"]
            if t and t["running"]:
                log("task: cancelled: %s" % t["title"])
                t.update(running=False, progress=None, error=CANCELLED)
                if self.current is not None:
                    self.current.set()
            if not self.i["run"]["running"]:
                self.i["pairing"] = None
        if not self.i["run"]["running"]:
            self._close_questions()

    def dismiss(self):
        with self.lock:
            if self.i["task"] and not self.i["task"]["running"]:
                self.i["task"] = None
            r = self.i["run"]
            if not r["running"] and (r["done"] or r["error"]):
                self.i["run"] = self._run()

    # ------------------------------------------------------------ iPhone

    def check_network(self):
        """Точка состояния LocalDevVPN, если сейчас ничего не идёт."""
        if self.busy():
            return

        def check():
            why = session_mod.route()
            with self.lock:
                self.i["device"]["vpn"] = why is None

        threading.Thread(target=check, daemon=True, name="route").start()

    def check_route(self):
        why = session_mod.route()
        with self.lock:
            self.i["device"]["vpn"] = why is None
        if why:
            raise session_mod.NoRoute(why)

    def device(self):
        """Живая сессия с iPhone (повторно, пока отвечает)."""
        with self.session_lock:
            s = self.session
            if s is not None:
                try:
                    dm = _bounded(lambda: services.developer_mode(s), 10, session_mod.NO_ROUTE)
                    with self.lock:
                        self.i["device"]["devmode"] = dm
                    return s
                except Exception:
                    log("device: the kept tunnel doesn't answer; opening a new one")
                    s.close()
                    self.session = None
            self.check_route()
            record = flow.load_record()
            if record is None:
                raise NotPairedYet("iPhone ещё не сопряжён.")
            s = _bounded(lambda: session_mod.Session(record), 45, session_mod.NO_ROUTE)
            try:
                values = services.device_values(s)
            except Exception:
                values = {}
            try:
                dm = services.developer_mode(s)
            except Exception:
                dm = None

            def field(k, rsd):
                for v in (values.get(k), s.properties.get(rsd)):
                    if isinstance(v, str) and v:
                        return v
                return ""

            with self.lock:
                self.i["device"].update(devmode=dm, paired=True,
                                        udid=field("UniqueDeviceID", "UniqueDeviceID") or s.udid,
                                        name=field("DeviceName", "DeviceName") or record.peer.name,
                                        model=field("ProductType", "ProductType") or record.peer.model,
                                        ios=field("ProductVersion", "OSVersion"))
            self.session = s
            return s

    def drop_session(self):
        with self.session_lock:
            if self.session is not None:
                self.session.close()
            self.session = None

    def pair_now(self):
        """Новое сопряжение. Код показывается на странице и в картинке в
        картинке, которая держит a-Shell живым, пока игрок в Настройках."""
        go = self.ask("pairing", "Сопряжение с iPhone", button="Начать сопряжение", steps=[
            "Нажмите «Начать сопряжение». Появится маленькое окно с кодом, не закрывайте его.",
            "Откройте Настройки › Конфиденциальность и безопасность › Режим разработчика.",
            "Прокрутите вниз и нажмите на пункт с Moonlight FH (Pair with Moonlight FH).",
            "Введите код-пароль iPhone, потом шестизначный код из окна.",
            "Вернитесь в %s." % ashell.app_name()], notes=[
            "Нет пункта «Режим разработчика»? Он появится после начала сопряжения.",
            "Сопряжение нужно один раз, потом установщик его помнит."]) is True
        if not go:
            raise Cancelled("Сопряжение отменено.")

        def on_event(kind, value):
            if kind == "waiting":
                with self.lock:
                    self.i["pairing"] = {"code": None}
                self.show("Ждём Настройки")
            elif kind == "code":
                code, attempt = value
                with self.lock:
                    self.i["pairing"] = {"code": code}
                self.show("Введите новый код в Настройках" if attempt > 1 else "Введите код в Настройках")
            elif kind == "wrong":
                with self.lock:
                    self.i["pairing"] = {"code": None}
                self.show("Неверный код. Нажмите на пункт Moonlight FH в Настройках ещё раз (попыток: %d)." % value)
            elif kind == "suspended":
                with self.lock:
                    if self.i["pairing"] is not None:
                        self.i["pairing"] = dict(self.i["pairing"], stopped=value)
            elif kind == "paired":
                self.show("Сопряжено с %s" % value)

        try:
            record = flow.run(on_event, getattr(self.local, "cancel", None))
        except flow.Failed as e:
            raise Cancelled("Сопряжение отменено.") if str(e) == flow.CANCELLED else Failure(str(e))
        finally:
            with self.lock:
                self.i["pairing"] = None
        self.drop_session()
        with self.lock:
            self.i["device"].update(paired=True, udid=record.peer.udid, name=record.peer.name,
                                    model=record.peer.model)
        return record

    def connect(self, allow_pairing):
        """Сессия с iPhone; если сопряжения нет или оно устарело, проходим его
        заново (когда это разрешено)."""
        paired_now = False
        while True:
            if flow.load_record() is None:
                if not allow_pairing:
                    raise Failure("iPhone ещё не сопряжён. Откройте установщик командой %s и нажмите кнопку."
                                  % COMMAND)
                self.set_step("pair", WAITING)
                self.pair_now()
                paired_now = True
                self.set_step("pair", ACTIVE)
            self.status("Подключаемся к iPhone")
            last = None
            for attempt in range(3 if paired_now else 1):
                if attempt:
                    time.sleep(3)
                    self.check_cancel()
                try:
                    s = self.device()
                    return s
                except (session_mod.OpenError, NotPairedYet) as e:
                    last = e
            if isinstance(last, session_mod.NotPaired) and not paired_now and allow_pairing:
                log("install: the iPhone no longer takes the saved pairing; pairing again")
                try:
                    os.remove(flow.record_path())
                except OSError:
                    pass
                continue
            if isinstance(last, session_mod.NoRoute):
                raise Failure(str(last))
            raise Failure("Не удалось связаться с iPhone (%s). Проверьте LocalDevVPN и попробуйте снова." % last)

    # ------------------------------------------------------------ Apple

    def apple(self):
        """Вход в Apple ID: сохранённый, пока Apple его принимает, иначе
        вопрос с почтой и паролем. Пароль уходит только в Apple и нигде не
        хранится."""
        with self.apple_lock:
            if self.apple_pair and self.apple_pair[1].token_fresh():
                return self.apple_pair
            saved = gsa.Account.load()
            if saved is not None:
                self.status("Входим по сохранённому входу")
                try:
                    self.apple_pair = gsa.resume()
                    return self.apple_pair
                except Exception as e:
                    log("apple: the saved sign-in didn't work (%s); asking for the password" % e)
            answer = self.ask("signin", "Вход в Apple ID", "Пароль уходит только в Apple и нигде не сохраняется. "
                              "Можно завести отдельный Apple ID только для установки.",
                              email=saved.email if saved else "")
            if not isinstance(answer, dict):
                raise Cancelled("Вход отменён.")
            email = str(answer.get("email") or "").strip().lower()
            password = str(answer.get("password") or "")
            if not email or not password:
                raise Cancelled("Вход отменён.")

            def ask_code(prompt):
                v = self.ask("code", "Код проверки", "Введите код, который Apple прислала на ваши устройства.",
                             ["%s\t%s" % (value, label) for value, label in prompt.options])
                return v if isinstance(v, str) else None

            client = http.Client(timeout=30, user_agent="moonlight-fh-install/%s" % VERSION)
            try:
                gs, account = gsa.login(email, password, ask_code, self.status, client)
            except gsa.Cancelled:
                raise Cancelled("Вход отменён.")
            finally:
                password = answer = None
            try:
                account.save()
            except OSError as e:
                raise Failure("Вход выполнен, но сохранить его не удалось: %s" % e)
            with self.lock:
                self.i["account"]["email"] = account.email
            self.apple_pair = (gs, account)
            return self.apple_pair

    def portal(self, apple):
        return portal_mod.Portal(apple[0], apple[1])

    def team(self, apple):
        """Команда, которая подписывает. Если их несколько, спрашиваем один раз."""
        saved = saved_team()
        if saved and saved[2] is not None:
            return portal_mod.Team(saved[0], saved[1], "", saved[2])
        self.status("Читаем команды разработчика")
        teams = self.portal(apple).teams()
        if not teams:
            raise Failure("У этого Apple ID нет команды разработчика.")
        team = teams[0]
        if len(teams) > 1:
            labels = ["%s · %s (%s)" % ("Бесплатная" if t.free else "Платная", t.name, t.id) for t in teams]
            pick = self.choose("Какой командой подписать?",
                               "С бесплатной приложение работает 7 дней, с платной год.", labels)
            if pick not in labels:
                raise Cancelled(CANCELLED)
            team = teams[labels.index(pick)]
        try:
            state.write_private(state.path("team"), "%s\n%s\n%s" % (team.id, team.name, "free" if team.free else "paid"))
        except OSError:
            pass
        with self.lock:
            self.i["account"].update(team=team.id, team_name=team.name, free=team.free)
        return team

    def context(self, apple, team):
        with self.lock:
            udid, name = self.i["device"]["udid"], self.i["device"]["name"] or "iPhone"
        return install.Context(self.portal(apple), team, udid, name, self.choose, self.status, self.progress)

    # ------------------------------------------------------------ установка

    def set_step(self, key, st):
        with self.lock:
            for s in self.i["run"]["steps"]:
                if s["key"] == key:
                    s["state"] = st

    def start(self, kind, job):
        """Запускает установку или продление как ход с шагами."""
        started_job = self._start()
        if started_job is None:
            raise Failure(BUSY)
        number, cancel = started_job
        with self.lock:
            self.i["run"] = dict(self._run(kind), running=True)
            self.i["task"] = None

        def run():
            self.local.cancel = cancel
            try:
                try:
                    done, error, guide = job(), None, None
                except Failure as e:
                    done, error, guide = None, str(e), e.guide
                except Exception as e:
                    done, error, guide = None, words(e), None
                with self.lock:
                    if self.job != number or cancel.is_set():
                        return
                    r = self.i["run"]
                    r.update(running=False, progress=None)
                    if error is None:
                        log("%s: done" % kind)
                        r["done"] = done
                    else:
                        log("%s: stopped: %s" % (kind, error))
                        st = PENDING if is_cancel(error) else FAILED
                        for s in r["steps"]:
                            if s["state"] in (ACTIVE, WAITING):
                                s["state"] = st
                                break
                        r["error"], r["guide"] = error, guide
                    self.i["question"], self.i["pairing"] = None, None
            finally:
                self.busy_lock.release()

        threading.Thread(target=run, daemon=True, name=kind).start()

    def start_install(self):
        self.start("install", self.install_run)

    def start_refresh(self):
        self.start("refresh", self.refresh_run)

    def cancel_run(self):
        with self.lock:
            r = self.i["run"]
            if r["running"]:
                r.update(running=False, progress=None, error=CANCELLED)
                for s in r["steps"]:
                    if s["state"] in (ACTIVE, WAITING):
                        s["state"] = PENDING
                if self.current is not None:
                    self.current.set()
            self.i["pairing"] = None
        self._close_questions()
        log("run: cancelled")

    def get_ipa(self):
        """IPA последнего релиза. Если GitHub не ответил, ставим копию,
        скачанную раньше. (путь, тег)"""
        self.status("Ищем последний релиз")
        try:
            rel = release.latest()
        except release.ReleaseError as e:
            k = release.kept()
            if k:
                log("install: %s; installing the kept %s" % (e, k.get("tag")))
                return release.kept_path(), k.get("tag") or ""
            raise Failure("%s Если GitHub недоступен, выключите LocalDevVPN, включите VPN, через который открывается "
                          "GitHub, и нажмите кнопку снова." % e)
        with self.lock:
            self.i["latest"] = rel.json()
        path = release.download(rel, lambda done, total: self.progress(
            "Скачиваем %s · %.1f из %.1f МБ" % (rel.tag, done / 1e6, total / 1e6), done * 100 // max(total, 1)))
        return path, rel.tag

    def wait_for_vpn(self):
        """Ждёт Wi-Fi и LocalDevVPN, переспрашивая игрока."""
        while True:
            why = session_mod.route()
            with self.lock:
                self.i["device"]["vpn"] = why is None
            if why is None:
                return
            if why == session_mod.NO_WIFI:
                raise Failure(why, {"title": "Нужен Wi-Fi", "action": None, "steps": [
                    "Подключитесь к Wi-Fi.", "Откройте LocalDevVPN и нажмите Connect.", "Вернитесь и нажмите кнопку снова."]})
            self.set_step("network", WAITING)
            if not self.guide("Включите LocalDevVPN", [
                    "Откройте приложение LocalDevVPN.", "Нажмите Connect.",
                    "Вернитесь в %s и нажмите «Продолжить»." % ashell.app_name()],
                    ["Moonlight FH уже скачан, дальше интернет через VPN не нужен."], "Продолжить"):
                raise Cancelled("Установка отменена.")
            self.set_step("network", ACTIVE)
            self.status("Проверяем LocalDevVPN")

    def check_device(self):
        with self.lock:
            devmode = self.i["device"]["devmode"]
        if devmode is False:
            raise Failure(DEVMODE_OFF, {"title": "Включите режим разработчика", "action": [
                "Показать его в Настройках", "devmode_show"], "steps": [
                "Настройки › Конфиденциальность и безопасность › Режим разработчика, включите.",
                "iPhone перезагрузится. Разблокируйте его и нажмите «Включить».",
                "Наберите %s в %s и нажмите кнопку снова." % (COMMAND, ashell.app_name())]})

    def install_run(self):
        # 1. Скачиваем по обычной сети, до LocalDevVPN.
        self.set_step("download", ACTIVE)
        ipa, tag = self.get_ipa()
        self.set_step("download", DONE)

        # 2. LocalDevVPN.
        self.set_step("network", ACTIVE)
        self.status("Проверяем Wi-Fi и LocalDevVPN")
        self.wait_for_vpn()
        self.set_step("network", DONE)

        # 3. Сопряжение и связь с iPhone.
        self.set_step("pair", ACTIVE)
        session = self.connect(True)
        self.check_device()
        self.set_step("pair", DONE)

        # 4. Apple ID.
        self.set_step("signin", ACTIVE)
        apple = self.apple()
        team = self.team(apple)
        self.set_step("signin", DONE)

        # 5. Подпись и установка.
        self.set_step("install", ACTIVE)
        ctx = self.context(apple, team)
        try:
            sh = install.shared(ctx)
            prepared = install.sign(ctx, sh, ipa)
        except (install.InstallError, portal_mod.PortalError, bundle.BundleError) as e:
            raise sign_failure(e)
        self.check_cancel()
        try:
            install.install(session, prepared, lambda stage, pct: self.progress(
                "%s %d%%" % ("Загружаем на iPhone" if stage == "Uploading" else "Устанавливаем", pct), pct))
        except install.InstallError as e:
            raise Failure(str(e))
        self.set_step("install", DONE)

        # 6. Готово.
        self.set_step("finish", ACTIVE)
        first = all(e.team != team.id for e in install.installed())
        install.save([e for e in install.installed() if e.original_id != APP_BUNDLE_ID])
        install.remember(install.Installed(
            bundle_id=prepared.bundle_id, original_id=prepared.original_id, name=prepared.name,
            version=prepared.version, tag=tag, ipa=ipa, team=team.id, cert_serial=prepared.cert_serial,
            expires=prepared.expires, installed_at=install.now()))
        self.set_step("finish", DONE)
        log("install: %s %s installed as %s" % (APP_NAME, tag, prepared.bundle_id))
        return {"title": "Moonlight FH %s установлен" % (prepared.version or tag), "trust": first,
                "expires": prepared.expires, "free": team.free}

    def refresh_run(self, allow_pairing=True):
        """Продлевает подпись: новый профиль, если сертификат тот же, иначе
        подпись и установка заново из сохранённой IPA."""
        entry = ours()
        if entry is None:
            raise Failure("Moonlight FH ещё не установлен через этот установщик. Нажмите «Установить».")
        self.set_step("download", DONE)
        self.set_step("network", ACTIVE)
        self.status("Проверяем Wi-Fi и LocalDevVPN")
        self.wait_for_vpn()
        self.set_step("network", DONE)
        self.set_step("pair", ACTIVE)
        session = self.connect(allow_pairing)
        self.set_step("pair", DONE)
        self.set_step("signin", ACTIVE)
        apple = self.apple()
        team = self.team(apple)
        self.set_step("signin", DONE)
        self.set_step("install", ACTIVE)
        ctx = self.context(apple, team)
        try:
            on_device = [a.get("CFBundleIdentifier") for a in services.installed_apps(session)]
        except Exception:
            on_device = []
        if on_device and entry.bundle_id not in on_device:
            install.save([e for e in install.installed() if e.bundle_id != entry.bundle_id])
            raise Failure("Moonlight FH больше нет на iPhone. Нажмите «Установить».")
        try:
            sh = install.shared(ctx)
            self.status("Продлеваем подпись")
            try:
                expires = install.refresh_profile(ctx, session, sh, entry)
            except install.InstallError as why:
                log("refresh: signing again: %s" % why)
                if not os.path.isfile(entry.ipa):
                    raise Failure("Сохранённой IPA больше нет. Нажмите «Обновить», чтобы поставить заново.")
                prepared = install.sign(ctx, sh, entry.ipa)
                install.install(session, prepared, lambda stage, pct: self.progress(
                    "%s %d%%" % ("Загружаем на iPhone" if stage == "Uploading" else "Устанавливаем", pct), pct))
                entry.cert_serial = prepared.cert_serial
                expires = prepared.expires
        except (install.InstallError, portal_mod.PortalError, bundle.BundleError) as e:
            raise sign_failure(e)
        entry.expires = expires
        install.remember(entry)
        self.set_step("install", DONE)
        self.set_step("finish", DONE)
        return {"title": "Подпись продлена", "trust": False, "expires": expires, "free": team.free}

    # ------------------------------------------------------------ настройки

    def sign_out(self):
        self.apple_pair = None
        for f in ("account.plist", "team", "anisette-server"):
            try:
                os.remove(state.path(f))
            except OSError:
                pass
        with self.lock:
            self.i["account"] = {"email": "", "team": "", "team_name": "", "free": None}

    def forget_pairing(self):
        self.drop_session()
        for f in (flow.record_path(), state.path("device-port")):
            try:
                os.remove(f)
            except OSError:
                pass
        with self.lock:
            self.i["device"] = {"paired": False, "name": "", "udid": "", "model": "", "ios": "", "devmode": None,
                                "vpn": None}

    def developer_mode(self):
        """Показывает переключатель режима разработчика в Настройках."""
        s = self.device()
        if services.developer_mode(s) is True:
            return "Режим разработчика уже включён."
        services.developer_mode_request(s, services.SHOW_DEVELOPER_MODE)
        return "Переключатель появился в Настройках › Конфиденциальность и безопасность."

    def update_installer(self):
        """Ставит свежую сборку установщика и перезапускает его."""
        from . import update
        version = update.run(self.status)
        if version is None:
            return "У вас последняя версия установщика (%s)." % VERSION

        def restart():
            time.sleep(1.5)
            log("update: %s is in place; starting it" % version)
            if self.on_updated:
                self.on_updated()

        threading.Thread(target=restart, daemon=True).start()
        return "Установщик обновлён до %s, страница перезагрузится сама." % version
