"""Тесты установщика Moonlight FH: выбор IPA из релиза, загрузка и проверка,
подпись, страница и её защита, установка и продление с подменёнными iPhone
и Apple, команда `fh refresh`.

    python3 -I tests/test_mlfh.py

MLFH_OFFLINE=1 пропускает тест, который качает настоящий релиз с GitHub."""

import contextlib
import datetime
import hashlib
import http.server
import io
import json
import os
import plistlib
import socket
import sys
import threading
import time
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from helpers import identity, macho, make_ipa, scratch  # noqa: E402
from mlfh import app as app_mod, http as http_mod, install, main, release, state, web  # noqa: E402
from mlfh.apple import portal  # noqa: E402
from mlfh.device import services  # noqa: E402
from mlfh.pairing import identity as pairing_identity  # noqa: E402

BID = "foghub.moonlight"


def info(bid, exe, extra=None):
    d = {"CFBundleIdentifier": bid, "CFBundleExecutable": exe, "CFBundleName": exe, "CFBundleShortVersionString": "2.0"}
    d.update(extra or {})
    return plistlib.dumps(d)


def record():
    return pairing_identity.PairingRecord(pairing_identity.HostIdentity.generate(), pairing_identity.Peer(
        "00008140-TEST", "11111111-2222-3333-4444-555555555555", "Test iPhone", "iPhone17,1", bytes(16), bytes(32)))


def ipa_bytes(bid=BID, version="2.0"):
    path = os.path.join(scratch("ipa"), "a.ipa")
    make_ipa(path, [("Payload/Moonlight.app/Info.plist", info(bid, "Moonlight", {"CFBundleShortVersionString": version}),
                     0o644), ("Payload/Moonlight.app/Moonlight", macho(0x8000), 0o755)])
    with open(path, "rb") as f:
        return f.read()


class Server:
    """Локальный сервер, отвечает из `routes` {путь: (статус, заголовки, тело)}."""

    def __init__(self, routes):
        self.routes, self.hits = routes, []
        owner = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, body=True):
                owner.hits.append(self.path)
                status, headers, data = owner.routes.get(self.path, (404, {}, b""))
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if body:
                    self.wfile.write(data)

            def do_GET(self):
                self.answer()

            def do_HEAD(self):
                self.answer(False)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Patching(unittest.TestCase):
    def setUp(self):
        self.saved = {}

    def patch(self, owner, name, value):
        self.saved.setdefault((owner, name), getattr(owner, name))
        setattr(owner, name, value)

    def tearDown(self):
        for (owner, name), value in self.saved.items():
            setattr(owner, name, value)


# ---------------------------------------------------------------- релиз

API_DOC = {"tag_name": "v2.0", "assets": [
    {"name": "LICENSE.txt", "browser_download_url": "https://x/LICENSE.txt", "digest": "sha256:" + "1" * 64},
    {"name": "Moonlight-FogHub-2.0-efc0429-unsigned.ipa",
     "browser_download_url": "https://github.com/simulaxx/moonlight-ios-fh/releases/download/v2.0/Moonlight-FogHub-2.0-efc0429-unsigned.ipa",
     "digest": "sha256:" + "AB" * 32},
    {"name": "SOURCE.txt", "browser_download_url": "https://x/SOURCE.txt"}]}


class Release(Patching):
    def test_the_ipa_is_picked_from_the_release(self):
        r = release.from_api(API_DOC)
        self.assertEqual((r.tag, r.version, r.name, r.sha256),
                         ("v2.0", "2.0", "Moonlight-FogHub-2.0-efc0429-unsigned.ipa", "ab" * 32))
        self.assertTrue(r.url.endswith("/v2.0/Moonlight-FogHub-2.0-efc0429-unsigned.ipa"))
        # Несколько IPA: берём ту, где есть Moonlight; без digest хеша нет.
        two = {"tag_name": "v3", "assets": [{"name": "debug.ipa", "browser_download_url": "u1"},
                                            {"name": "Moonlight-FH.ipa", "browser_download_url": "u2"}]}
        r = release.from_api(two)
        self.assertEqual((r.url, r.sha256), ("u2", None))
        with self.assertRaises(release.ReleaseError):
            release.from_api({"tag_name": "v1", "assets": [{"name": "SOURCE.txt", "browser_download_url": "u"}]})
        with self.assertRaises(release.ReleaseError):
            release.from_api({"message": "Not Found"})

    def test_tags_pages_and_versions(self):
        self.assertEqual(release.tag_of("https://github.com/a/b/releases/tag/v2.0"), "v2.0")
        self.assertIsNone(release.tag_of("https://github.com/a/b/releases"))
        html = ('<a href="/simulaxx/moonlight-ios-fh/releases/download/v2.1/LICENSE.txt">'
                '<a href="/simulaxx/moonlight-ios-fh/releases/download/v2.1/Moonlight-FogHub-2.1-abc-unsigned.ipa">')
        r = release.from_page("v2.1", html)
        self.assertEqual(r.url, release.WEB + "/simulaxx/moonlight-ios-fh/releases/download/v2.1/"
                                              "Moonlight-FogHub-2.1-abc-unsigned.ipa")
        self.assertIsNone(r.sha256)
        self.assertEqual(release.version_numbers("v2.0"), (2, 0))
        self.assertEqual(release.version_numbers("2.0.1-beta"), (2, 0, 1))
        self.assertGreater(release.version_numbers("v2.1"), release.version_numbers("2.0"))
        self.assertEqual(app_mod.what_to_do(None, None), "install")
        entry = install.Installed(version="2.0", original_id=BID)
        self.assertEqual(app_mod.what_to_do(entry, {"version": "2.0"}), "refresh")
        self.assertEqual(app_mod.what_to_do(entry, {"version": "2.1"}), "update")
        self.assertEqual(app_mod.what_to_do(entry, None), "refresh")

    def test_latest_from_the_api_then_from_the_page(self):
        doc = json.dumps(API_DOC).encode()
        repo = "/repos/simulaxx/moonlight-ios-fh/releases/latest"
        s = Server({repo: (200, {"Content-Type": "application/json"}, doc)})
        try:
            self.patch(release, "API", s.url)
            self.patch(release, "WEB", s.url)
            self.assertEqual(release.latest().tag, "v2.0")
            # API ограничил запросы: тег из редиректа, IPA со страницы релиза.
            s.routes = {repo: (403, {}, b"rate limited"),
                        "/simulaxx/moonlight-ios-fh/releases/latest": (
                            302, {"Location": "https://github.com/simulaxx/moonlight-ios-fh/releases/tag/v2.5"}, b""),
                        "/simulaxx/moonlight-ios-fh/releases/expanded_assets/v2.5": (200, {}, (
                            b'<a href="/simulaxx/moonlight-ios-fh/releases/download/v2.5/Moonlight-FH-2.5.ipa">'))}
            r = release.latest()
            self.assertEqual((r.tag, r.url, r.sha256),
                             ("v2.5", s.url + "/simulaxx/moonlight-ios-fh/releases/download/v2.5/Moonlight-FH-2.5.ipa", None))
            s.routes = {}
            with self.assertRaises(release.ReleaseError) as e:
                release.latest()
            self.assertIn("последний релиз", str(e.exception))
        finally:
            s.close()

    def test_downloads_are_checked_kept_and_reused(self):
        ipa = ipa_bytes()
        sha = hashlib.sha256(ipa).hexdigest()
        s = Server({"/a.ipa": (200, {}, ipa), "/page": (200, {}, b"<html>no</html>"),
                    "/other.ipa": (200, {}, ipa_bytes("com.example.other"))})
        try:
            seen = []
            dest = release.download(release.Release("v2.0", s.url + "/a.ipa", "a.ipa", sha),
                                    lambda done, total: seen.append((done, total)))
            self.assertEqual(dest, release.kept_path())
            self.assertEqual(seen[-1], (len(ipa), len(ipa)))
            kept = release.kept()
            self.assertEqual((kept["tag"], kept["version"], kept["sha256"]), ("v2.0", "2.0", sha))
            hits = len(s.hits)
            release.download(release.Release("v2.0", s.url + "/a.ipa", "a.ipa", sha), lambda d, t: None)
            self.assertEqual(len(s.hits), hits, "тот же релиз второй раз не качается")
            with self.assertRaises(release.ReleaseError) as e:
                release.download(release.Release("v2.1", s.url + "/a.ipa", "a.ipa", "0" * 64), lambda d, t: None)
            self.assertIn("SHA-256", str(e.exception))
            with self.assertRaises(release.ReleaseError) as e:
                release.download(release.Release("v2.1", s.url + "/page", "x.ipa"), lambda d, t: None)
            self.assertIn("не IPA", str(e.exception))
            with self.assertRaises(release.ReleaseError) as e:
                release.download(release.Release("v2.1", s.url + "/other.ipa", "x.ipa"), lambda d, t: None)
            self.assertIn("не Moonlight FH", str(e.exception))
            self.assertEqual(release.kept()["tag"], "v2.0", "неудачная загрузка не портит скачанную копию")
        finally:
            s.close()


# ---------------------------------------------------------------- подпись

class FakePortal:
    def __init__(self, cert, refuse_memory=False):
        self.cert, self.refuse_memory, self.calls = cert, refuse_memory, []

    def add_app_id(self, team, identifier, name):
        self.calls.append(("add_app_id", identifier))
        return portal.AppId("ID-" + identifier, identifier, name, {}, 0)

    def add_capability(self, team, app, capability):
        self.calls.append(("add_capability", app.identifier, capability))
        if self.refuse_memory:
            raise portal.PortalError("not for you")

    def profile(self, team, app):
        p = {"Entitlements": {"application-identifier": "%s.%s" % (team, app.identifier), "get-task-allow": True},
             "ExpirationDate": datetime.datetime(2030, 1, 2, 3, 4, 5), "DeveloperCertificates": [self.cert.der]}
        return b"cms-head" + plistlib.dumps(p) + b"cms-tail"


class Sign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ident, _, _ = identity()
        cls.cert = portal.DevCert(ident.leaf, ident.key, "SERIAL123456", "MACHINE-ID")
        cls.chain = install.chain
        install.chain = lambda leaf: []         # тестовый сертификат не ведёт к корню Apple

    @classmethod
    def tearDownClass(cls):
        install.chain = cls.chain

    def sign(self, src, refuse_memory=False, app_ids=()):
        fake = FakePortal(self.cert, refuse_memory)
        team = portal.Team("TEAM123456", "Test", "", True)
        ctx = install.Context(fake, team, "00008140-TEST", "Test iPhone", lambda *a: None, lambda t: None,
                              lambda t, p: None)
        prepared = install.sign(ctx, install.Shared(self.cert, list(app_ids)), src)
        with zipfile.ZipFile(prepared.ipa) as z:
            out = {n: z.read(n) for n in z.namelist()}
        return prepared, fake, out

    def test_identifiers(self):
        self.assertEqual(install.new_identifier(BID, "T1"), "foghub.moonlight.T1")
        self.assertEqual(install.new_identifier("foghub.moonlight.T1", "T1"), "foghub.moonlight.T1")
        self.assertEqual(install.extension_identifier("foghub.moonlight.Widget", BID, BID + ".T1"),
                         "foghub.moonlight.T1.Widget")

    def test_every_apple_certificate_chains_to_a_root(self):
        from mlfh import der
        for name in install.INTERMEDIATES:
            i = der.cert_info(install._cert(name))
            self.assertTrue(any(der.cert_info(install._cert(r)).subject == i.issuer for r in install.ROOTS), name)

    def test_moonlight_gets_its_team_suffix_and_goes_on_without_memory(self):
        src = os.path.join(scratch("in"), "in.ipa")
        make_ipa(src, [("Payload/Moonlight.app/Info.plist", info(BID, "Moonlight"), 0o644),
                       ("Payload/Moonlight.app/Moonlight", macho(0x8000), 0o755),
                       ("Payload/Moonlight.app/PlugIns/W.appex/Info.plist", info(BID + ".Widget", "W"), 0o644),
                       ("Payload/Moonlight.app/PlugIns/W.appex/W", macho(0x8000), 0o755)])
        prepared, fake, out = self.sign(src, refuse_memory=True)
        self.assertEqual((prepared.bundle_id, prepared.original_id), ("foghub.moonlight.TEAM123456", BID))
        self.assertEqual(fake.calls[0], ("add_app_id", "foghub.moonlight.TEAM123456"))
        self.assertEqual(len([c for c in fake.calls if c[0] == "add_app_id"]), 1, "одно App ID на приложение")
        self.assertEqual(plistlib.loads(out["Payload/Moonlight.app/Info.plist"])["CFBundleIdentifier"],
                         "foghub.moonlight.TEAM123456")
        self.assertEqual(plistlib.loads(out["Payload/Moonlight.app/PlugIns/W.appex/Info.plist"])["CFBundleIdentifier"],
                         "foghub.moonlight.TEAM123456.Widget")
        self.assertNotIn("ALTCertificate.p12", " ".join(out), "никаких вложений от AltStore")

    def test_a_free_team_out_of_app_ids(self):
        src = os.path.join(scratch("in"), "in.ipa")
        with open(src, "wb") as f:
            f.write(ipa_bytes())
        full = [portal.AppId(str(n), "com.x%d.TEAM123456" % n, "X", {}, 1900000000 + n) for n in range(10)]
        with self.assertRaises(install.InstallError) as e:
            self.sign(src, app_ids=full)
        self.assertIn("все 10 App ID", str(e.exception))
        self.assertEqual(app_mod.sign_failure(e.exception).guide["title"], "Закончились App ID")

    @unittest.skipIf(os.environ.get("MLFH_OFFLINE"), "без сети")
    def test_the_real_release_signs_without_special_cases(self):
        """Настоящая IPA последнего релиза moonlight-ios-fh: скачивается через
        latest(), сверяется по хешу и подписывается без особых случаев."""
        try:
            rel = release.latest()
            path = release.download(rel, lambda d, t: None)
        except release.ReleaseError as e:
            self.skipTest("GitHub недоступен: %s" % e)
        self.assertTrue(rel.sha256, "API отдал хеш IPA")
        self.assertEqual(release.check_ipa(path).id, BID)
        prepared, fake, out = self.sign(path)
        self.assertEqual(prepared.bundle_id, BID + ".TEAM123456")
        app = next(n for n in out if n.endswith(".app/Info.plist") and n.count("/") == 2).rsplit("/", 1)[0]
        main_info = plistlib.loads(out[app + "/Info.plist"])
        self.assertEqual(main_info["CFBundleIdentifier"], BID + ".TEAM123456")
        self.assertIn(app + "/embedded.mobileprovision", out)
        self.assertIn(app + "/_CodeSignature/CodeResources", out)
        for fw in {n.split("/Frameworks/")[1].split("/")[0] for n in out if "/Frameworks/" in n}:
            self.assertIn("%s/Frameworks/%s/_CodeSignature/CodeResources" % (app, fw), out, fw)


# ---------------------------------------------------------------- страница

class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            os.environ["MLFH_DEVICE"] = "127.0.0.1:%d" % s.getsockname()[1]
        cls.app = app_mod.App()
        cls.key = os.urandom(16).hex()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.web = web.Web(cls.app, cls.port, cls.key, lambda: None)
        cls.web.start()

    @classmethod
    def tearDownClass(cls):
        cls.web.stop()
        os.environ.pop("MLFH_DEVICE", None)

    def request(self, method, path, body=None, headers=None):
        c = http_mod.Client(timeout=10, fresh=True)
        r = c.request(method, "http://127.0.0.1:%d%s" % (self.port, path), headers=headers or {}, body=body, follow=False)
        return r.status, r.headers, r.read()

    def action(self, **r):
        _, _, body = self.request("POST", "/%s/api/action" % self.key, json.dumps(r).encode(),
                                  {"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % self.port})
        return json.loads(body)

    def test_the_page_sets_text_never_markup(self):
        with open(os.path.join(helpers.ROOT, "mlfh", "web.html"), encoding="utf-8") as f:
            page = f.read()
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(risky, page)
        self.assertIn("prefers-color-scheme: dark", page)
        for name in web.ASSETS:
            with open(os.path.join(helpers.ROOT, "mlfh", "assets", name + ".png"), "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG", name)

    def test_the_key_the_host_and_the_origin(self):
        status, headers, page = self.request("GET", "/%s/" % self.key)
        self.assertEqual(status, 200)
        self.assertIn("<title>Moonlight FH</title>".encode(), page)
        self.assertIn("frame-ancestors 'none'", headers.get("Content-Security-Policy"))
        self.assertEqual(self.request("GET", "/%s" % self.key)[0], 301)
        self.assertEqual(self.request("GET", "/%s/" % ("0" * 32))[0], 404)
        with socket.create_connection(("127.0.0.1", self.port)) as s:
            s.sendall(("GET /%s/ HTTP/1.0\r\nHost: evil.example:%d\r\n\r\n" % (self.key, self.port)).encode())
            self.assertTrue(s.recv(64).startswith(b"HTTP/1.0 403"))
        self.assertEqual(self.request("POST", "/%s/api/action" % self.key, b'{"action":"check"}',
                                      {"Content-Type": "application/json", "Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/%s/api/action" % self.key, b'{"action":"check"}',
                                      {"Content-Type": "text/plain"})[0], 404)
        self.assertEqual(self.request("GET", "/%s/assets/icon.png" % self.key)[2][:4], b"\x89PNG")
        self.assertEqual(self.request("GET", "/%s/assets/../web.py" % self.key)[0], 404)
        ping = json.loads(self.request("GET", "/%s/api/ping" % self.key)[2])
        self.assertTrue(ping["mlfh"] is True and ping["boot"] == app_mod.boot_id())

    def test_the_state_never_carries_a_password(self):
        s = json.loads(self.request("GET", "/%s/api/state" % self.key)[2])
        for k in ("device", "account", "run", "installed", "latest", "next", "command"):
            self.assertIn(k, s)
        self.assertEqual(s["command"], "fh")
        self.assertEqual([x["key"] for x in s["run"]["steps"]], list(app_mod.STEPS))
        self.assertNotIn("password", json.dumps(s).lower())

    def test_actions(self):
        self.assertFalse(self.action(action="nope")["ok"])
        go, first = threading.Event(), self.app.install_run

        def held():
            go.wait(10)
            return first()
        self.app.install_run = held
        try:
            self.assertTrue(self.action(action="install")["ok"])
            self.assertEqual(self.action(action="install"), {"ok": False, "message": app_mod.BUSY})
            self.action(action="cancel")
            self.assertEqual(self.app.snapshot()["run"]["error"], "Отменено.")
        finally:
            go.set()
            del self.app.install_run
        for _ in range(100):
            if not self.app.busy():
                break
            time.sleep(0.1)


# ---------------------------------------------------------------- установка и продление

class Session:
    udid, properties = "00008140-TEST", {}

    def close(self):
        pass


class Run(Patching):
    """Установка по шагам: iPhone, Apple и загрузка подменены, на вопросы
    отвечаем, как ответила бы страница."""

    def setUp(self):
        super().setUp()
        self.rec = record()
        self.ipa = os.path.join(scratch("dl"), "Moonlight.ipa")
        with open(self.ipa, "wb") as f:
            f.write(ipa_bytes())
        self.order = []
        self.patch(app_mod.session_mod, "route", lambda: self.order.append("route") or None)
        self.patch(app_mod.flow, "load_record", lambda: self.rec)
        self.patch(app_mod.App, "device", lambda a: Session())
        self.patch(app_mod.App, "apple", lambda a: (None, None))
        self.patch(app_mod.App, "team", lambda a, apple: portal.Team("TEAM123456", "Test", "", True))
        self.patch(release, "latest", lambda: release.Release("v2.0", "https://x/M.ipa", "M.ipa", "a" * 64))
        self.patch(release, "download", lambda rel, progress: self.order.append("download") or self.ipa)
        cert = portal.DevCert(b"der", None, "SERIAL", "MID")
        self.patch(install, "shared", lambda ctx: install.Shared(cert, []))
        self.signed = []
        self.patch(install, "sign", lambda ctx, sh, ipa: self.signed.append(ipa) or install.Prepared(
            ipa=ipa, source=ipa, bundle_id=BID + ".TEAM123456", original_id=BID, name="Moonlight FH", version="2.0",
            expires=int(time.time()) + 7 * 86400 - 60, cert_serial="SERIAL"))
        self.patch(install, "install", lambda session, prepared, status: status("Uploading", 50))
        install.save([])

    def wait(self, a, cond, what):
        for _ in range(200):
            if cond(a.snapshot()):
                return
            time.sleep(0.05)
        self.fail("timed out: " + what)

    def test_install_through_its_steps(self):
        a = app_mod.App()
        self.assertEqual(a.snapshot()["next"], "install")
        a.start_install()
        self.wait(a, lambda s: not s["run"]["running"], "конец установки")
        run = a.snapshot()["run"]
        self.assertEqual(run["error"], "")
        self.assertEqual([s["state"] for s in run["steps"]], ["done"] * len(app_mod.STEPS))
        self.assertEqual((run["done"]["title"], run["done"]["trust"], run["done"]["free"]),
                         ("Moonlight FH 2.0 установлен", True, True))
        self.assertEqual(self.order[:2], ["download", "route"], "IPA качается до LocalDevVPN")
        e = install.installed()
        self.assertEqual([(x.bundle_id, x.tag, x.ipa) for x in e], [(BID + ".TEAM123456", "v2.0", self.ipa)])
        snap = a.snapshot()
        self.assertEqual(snap["next"], "refresh")
        self.assertEqual(main.days_left(snap["installed"]["expires"]), 7)

    def test_localdevvpn_is_asked_for_after_the_download(self):
        routes = iter([app_mod.session_mod.NO_VPN, None])
        self.patch(app_mod.session_mod, "route", lambda: next(routes))
        a = app_mod.App()
        a.start_install()
        self.wait(a, lambda s: s["question"], "просьба включить LocalDevVPN")
        s = a.snapshot()
        self.assertEqual((s["question"]["kind"], s["question"]["title"]), ("guide", "Включите LocalDevVPN"))
        steps = {x["key"]: x["state"] for x in s["run"]["steps"]}
        self.assertEqual((steps["download"], steps["network"]), ("done", "waiting"))
        a.answer(s["question"]["id"], True)
        self.wait(a, lambda s: not s["run"]["running"], "конец установки")
        self.assertEqual(a.snapshot()["run"]["error"], "")

    def test_without_github_the_kept_copy_is_installed(self):
        def down():
            raise release.ReleaseError("нет сети")
        self.patch(release, "latest", down)
        self.patch(release, "kept", lambda ipa=None: None)
        a = app_mod.App()
        a.start_install()
        self.wait(a, lambda s: not s["run"]["running"], "конец установки")
        self.assertIn("нет сети", a.snapshot()["run"]["error"])
        self.patch(release, "kept", lambda ipa=None: {"tag": "v1.9", "version": "1.9"})
        self.patch(release, "kept_path", lambda: self.ipa)
        a.start_install()
        self.wait(a, lambda s: not s["run"]["running"], "конец установки")
        self.assertEqual(a.snapshot()["run"]["error"], "")
        self.assertEqual(install.installed()[0].tag, "v1.9")

    def test_cancel_while_a_popup_waits(self):
        self.patch(app_mod.App, "apple", lambda a: a.ask("signin", "Вход") or (_ for _ in ()).throw(
            app_mod.Cancelled("Вход отменён.")))
        a = app_mod.App()
        a.start_install()
        self.wait(a, lambda s: s["question"], "вопрос о входе")
        a.cancel_run()
        run = a.snapshot()["run"]
        self.assertEqual((run["running"], run["error"]), (False, "Отменено."))
        self.assertEqual({s["key"]: s["state"] for s in run["steps"]}["signin"], "pending")
        for _ in range(100):
            if not a.busy():
                break
            time.sleep(0.05)
        self.assertFalse(a.busy())
        self.assertEqual(self.signed, [])

    def test_steps_and_guides(self):
        self.assertEqual(app_mod.sign_failure(Exception("x 2160 y")).guide["title"], "Подтвердите почту Apple ID")
        self.assertIsNone(app_mod.sign_failure(Exception("something else")).guide)
        self.assertTrue(app_mod.is_cancel("Вход отменён.") and app_mod.is_cancel("Отменено."))


class Refresh(Patching):
    """Продление: новый профиль, если сертификат тот же, иначе подпись заново
    из сохранённой IPA; и команда `fh refresh`."""

    @classmethod
    def setUpClass(cls):
        ident, _, _ = identity()
        cls.cert = portal.DevCert(ident.leaf, ident.key, "SERIAL", "MID")

    def setUp(self):
        super().setUp()
        self.fake = FakePortal(self.cert)
        self.fake.app_ids = lambda team: [portal.AppId("A1", BID + ".TEAM123456", "Moonlight FH", {}, 0)]
        self.patch(app_mod.session_mod, "route", lambda: None)
        self.patch(app_mod.flow, "load_record", lambda: record())
        self.patch(app_mod.App, "device", lambda a: Session())
        self.patch(app_mod.App, "apple", lambda a: (None, None))
        self.patch(app_mod.App, "portal", lambda a, apple: self.fake)
        self.patch(app_mod.App, "team", lambda a, apple: portal.Team("TEAM123456", "Test", "", True))
        self.patch(install, "shared", lambda ctx: install.Shared(self.cert, ctx.portal.app_ids("TEAM123456")))
        self.on_device = [BID + ".TEAM123456"]
        self.patch(services, "installed_apps", lambda s: [{"CFBundleIdentifier": b} for b in self.on_device])
        self.profiles = []
        self.patch(services, "install_profile", lambda s, profile: self.profiles.append(profile))
        self.signed = []
        self.patch(install, "sign", lambda ctx, sh, ipa: self.signed.append(ipa) or install.Prepared(
            ipa=ipa, source=ipa, bundle_id=BID + ".TEAM123456", original_id=BID, name="Moonlight FH", version="2.0",
            expires=1900000000, cert_serial="SERIAL"))
        self.patch(install, "install", lambda session, prepared, status: None)
        self.ipa = os.path.join(scratch("kept"), "m.ipa")
        with open(self.ipa, "wb") as f:
            f.write(b"PK")
        try:
            os.remove(state.path("running"))
        except OSError:
            pass

    def entry(self, serial):
        install.save([install.Installed(bundle_id=BID + ".TEAM123456", original_id=BID, name="Moonlight FH",
                                        version="2.0", tag="v2.0", ipa=self.ipa, team="TEAM123456",
                                        cert_serial=serial, installed_at=1)])

    def command(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main.main(list(argv))
        return code, out.getvalue()

    def test_a_new_profile_when_the_certificate_is_the_same(self):
        self.entry("SERIAL")
        code, out = self.command("refresh")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("Подпись продлена"), out)
        self.assertEqual((len(self.profiles), self.signed), (1, []))
        self.assertEqual(install.installed()[0].expires, 1893553445)

    def test_signed_again_with_another_certificate(self):
        self.entry("OLD")
        self.assertEqual(self.command("refresh")[0], 0)
        self.assertEqual((self.profiles, self.signed), ([], [self.ipa]))
        self.assertEqual(install.installed()[0].cert_serial, "SERIAL")

    def test_gone_from_the_iphone_or_never_installed(self):
        self.entry("SERIAL")
        self.on_device = ["com.other"]
        code, out = self.command("refresh")
        self.assertEqual(code, 1)
        self.assertIn("Moonlight FH больше нет на iPhone", out)
        self.assertEqual(install.installed(), [])
        code, out = self.command("refresh")
        self.assertEqual(code, 1)
        self.assertIn("ещё не установлен", out)
        self.assertEqual(self.command("refresh", "x")[0], 2)

    def test_a_question_only_the_page_can_answer(self):
        self.entry("SERIAL")

        def team(a, apple):
            a.choose("Какой командой подписать?", "", ["Одна", "Другая"])
            raise app_mod.Cancelled("Отменено.")
        self.patch(app_mod.App, "team", team)
        code, out = self.command("refresh")
        self.assertEqual(code, 1)
        self.assertIn("нужен ответ на странице (Какой командой подписать?)", out)

    def test_without_pairing_the_command_does_not_pair(self):
        self.entry("SERIAL")
        self.patch(app_mod.flow, "load_record", lambda: None)
        code, out = self.command("refresh")
        self.assertEqual(code, 1)
        self.assertIn("ещё не сопряжён", out)

    def test_the_running_installer_refreshes(self):
        self.entry("SERIAL")
        a = app_mod.App()
        key = os.urandom(16).hex()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = web.Web(a, port, key, lambda: None)
        server.start()
        try:
            main.Running(port, key).save()
            code, out = self.command("refresh")
            self.assertEqual(code, 0, out)
            self.assertEqual(a.snapshot()["run"]["done"]["title"], "Подпись продлена")
        finally:
            server.stop()
            os.remove(state.path("running"))


if __name__ == "__main__":
    unittest.main()
