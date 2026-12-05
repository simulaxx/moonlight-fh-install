"""Из IPA в приложение на iPhone, подписанное так, как подписывает
SideInstaller (его isideload, `Engine.performSign`):

* Один App ID на приложение: bundle ID с командой на конце, например
  foghub.moonlight.ABCDE12345. Создаётся, только если у команды его нет.
* Increased Memory Limit на App ID, если Apple его даёт; отказ не мешает.
* Расширения подписываются профилем приложения под его ID с суффиксом.

Потом установка (AFC в /PublicStaging, installation_proxy) и запись, по
которой работает продление."""

import calendar
import datetime
import json
import os
import pkgutil
import time
from concurrent.futures import ThreadPoolExecutor

from . import der, state
from .apple import portal as portal_mod
from .device import services
from .log import line as log
from .sign import bundle, codesign

INCREASED_MEMORY = "INCREASED_MEMORY_LIMIT"
INCREASED_MEMORY_ENTITLEMENT = "com.apple.developer.kernel.increased-memory-limit"

KEEP_IT = "Ничего не отзывать"


class InstallError(Exception):
    pass


class Shared:
    """Что установка или продление один раз берут у Apple для всех приложений:
    сертификат и App ID команды.
    """

    def __init__(self, cert, app_ids):
        self.cert, self.app_ids = cert, app_ids


class Context:
    """`ask(title, message, options)` возвращает выбор пользователя, None значит отмену.
    `status(text)` и `progress(text, pct)` пишут на страницу.
    """

    def __init__(self, portal, team, udid, device_name, ask, status, progress):
        self.portal, self.team, self.udid, self.device_name = portal, team, udid, device_name
        self.ask, self.status, self.progress = ask, status, progress


def date(unix):
    return time.strftime("%Y-%m-%d", time.gmtime(unix))


def certificate(ctx):
    """Сертификат для подписи. Если на Apple ID нет места под новый (7460),
    пользователь сам выбирает, какой отозвать. Без вопроса ничего не отзываем.
    """
    team = ctx.team.id
    try:
        return ctx.portal.certificate(team)
    except portal_mod.PortalError as e:
        if e.code != portal_mod.CERTS_FULL:
            raise InstallError(str(e))
    certs = ctx.portal.certificate_list(team)
    labels = ["Отозвать %s%s (…%s)" % (c.name, " до %s" % date(c.expires) if c.expires else "", c.serial[-6:])
              for c in certs]
    message = ("На Apple ID нет места для нового сертификата. Если отозвать один, приложения, подписанные им, "
               "перестанут открываться, пока их не подпишут заново.")
    pick = ctx.ask("Нет места для сертификата", message, labels + [KEEP_IT])
    if pick not in labels:
        raise InstallError("Остановлено, ничего не отозвано.")
    c = certs[labels.index(pick)]
    ctx.status("Revoking the certificate")
    log("install: revoking certificate %s (%s)" % (c.serial, c.name))
    ctx.portal.revoke(team, c.serial)
    return ctx.portal.certificate(team)


def shared(ctx):
    """Сертификат, регистрация iPhone в команде и App ID команды, всё сразу."""
    ctx.status("Registering this iPhone and getting the certificate")
    team = ctx.team.id
    with ThreadPoolExecutor(3) as pool:
        cert = pool.submit(certificate, ctx)
        device = pool.submit(ctx.portal.ensure_device, team, ctx.udid, ctx.device_name)
        app_ids = pool.submit(ctx.portal.app_ids, team)
        try:
            device.result()
        except portal_mod.PortalError as e:
            raise InstallError("Apple wouldn't register this iPhone (%s)." % e)
        return Shared(cert.result(), app_ids.result())


class Prepared:
    """Подписанная IPA, готовая к установке. `bundle_id` с командой на
    конце, `expires` конец профиля (unix, 0 если неизвестен)."""

    def __init__(self, **kw):
        self.watch_apps = []
        self.__dict__.update(kw)


def new_identifier(original, team):
    """Идентификатор приложения: исходный и команда после него."""
    return original if original.endswith("." + team) else "%s.%s" % (original, team)


def extension_identifier(ext, main_old, main_new):
    """Идентификатор расширения под новым идентификатором приложения."""
    if ext.startswith(main_old + "."):
        return "%s.%s" % (main_new, ext[len(main_old) + 1:])
    return "%s.%s" % (main_new, ext.rsplit(".", 1)[-1] or "extension")


INTERMEDIATES = ("AppleWWDRCAG3.cer", "AppleWWDRCAG4.cer", "AppleWWDRCAG5.cer", "AppleWWDRCAG6.cer",
                 "AppleWWDRCAG2.cer")
ROOTS = ("AppleRootCA.cer", "AppleRootCAG3.cer")


def _cert(name):
    return pkgutil.get_data(__package__, "certs/" + name)


def chain(leaf):
    """Промежуточный и корневой сертификаты Apple для выданного сертификата."""
    info = der.cert_info(leaf)
    for name in INTERMEDIATES:
        cert = _cert(name)
        try:
            i = der.cert_info(cert)
        except ValueError:
            continue
        if i.subject != info.issuer:
            continue
        out = [cert]
        for root in ROOTS:
            r = _cert(root)
            if der.cert_info(r).subject == i.issuer:
                out.append(r)
                break
        return out
    raise InstallError("сертификат Apple выдан неизвестным удостоверяющим центром")


def _unix(v):
    if isinstance(v, datetime.datetime):
        return calendar.timegm(v.utctimetuple())
    return 0


def sign(ctx, sh, ipa_path):
    """Подписывает IPA из `ipa_path` для этого iPhone."""
    team = ctx.team.id
    ctx.status("Читаем приложение")
    shown = [-1]

    def reading(done, total):
        pct = done * 100 // max(total, 1)
        if pct != shown[0]:
            shown[0] = pct
            ctx.progress("Читаем приложение", pct)

    ipa = bundle.Ipa(ipa_path, reading)
    main = ipa.main_app()
    bundles = ipa.bundles()
    if ipa.watch_apps:
        log("install: %s: приложение для Apple Watch пропущено (%s)" % (main.name, ", ".join(ipa.watch_apps)))
    main_new = new_identifier(main.id, team)

    app_id = next((a for a in sh.app_ids if a.identifier == main_new), None)
    if app_id is None:
        if ctx.team.free and len(sh.app_ids) >= portal_mod.FREE_APP_IDS:
            nxt = min((a.expires for a in sh.app_ids if a.expires > 0), default=None)
            raise InstallError("На этом Apple ID на этой неделе заняты все %d App ID.%s" % (
                portal_mod.FREE_APP_IDS, " Следующий освободится %s." % date(nxt) if nxt else ""))
        ctx.status("Регистрируем App ID")
        try:
            app_id = ctx.portal.add_app_id(team, main_new, main.name)
        except portal_mod.PortalError as e:
            if e.code in (9120, 9401) or "maximum" in e.message.lower():
                raise InstallError("Apple не даёт App ID на этой неделе (%s). Подождите, пока освободится старый."
                                   % e)
            raise InstallError("Apple отказала в App ID %s (%s)." % (main_new, e))
        log("install: новый App ID %s" % app_id.identifier)
        sh.app_ids.append(app_id)

    ctx.status("Включаем Increased Memory Limit")
    try:
        ctx.portal.add_capability(team, app_id, INCREASED_MEMORY)
    except portal_mod.PortalError as e:
        log("install: Increased Memory Limit пропущен: %s" % e)
    ctx.status("Получаем профиль")
    try:
        profile = ctx.portal.profile(team, app_id)
    except portal_mod.PortalError as e:
        raise InstallError("Apple не выдала профиль для %s (%s)." % (main.name, e))
    p = bundle.profile_plist(profile)
    expires = _unix(p.get("ExpirationDate"))
    entitlements = p.get("Entitlements")
    if not isinstance(entitlements, dict):
        raise InstallError("В профиле Apple нет entitlements")
    entitlements = dict(entitlements)
    entitlements["application-identifier"] = "%s.%s" % (team, main_new)
    entitlements["com.apple.developer.team-identifier"] = team

    planned = {}
    for b in bundles:
        if b.kind == bundle.FRAMEWORK:
            continue
        new_id = main_new if b.dir == main.dir else extension_identifier(b.id, main.id, main_new)
        planned[b.dir] = bundle.Signing(new_id, profile, dict(entitlements))

    cert = sh.cert
    leaf_info = der.cert_info(cert.der)
    common_name = der.name_value(leaf_info.subject, "2.5.4.3") or ""
    plan = bundle.Plan(codesign.Identity(cert.der, chain(cert.der), cert.key, team, common_name), planned, {}, [])
    ctx.status("Подписываем")
    started = time.monotonic()
    out = signed_path()
    packing = bundle.sign(ipa, plan, out,
                          lambda n, t: ctx.progress("Подписываем %d из %d" % (n, t), n * 100 // max(t, 1)))
    ctx.status("Упаковываем")
    size = ipa.write(packing)
    log("install: подписано за %.1f с (%.1f МБ)" % (time.monotonic() - started, size / 1e6))
    return Prepared(ipa=out, source=ipa_path, bundle_id=main_new, original_id=main.id, name=main.name,
                    version=main.version, expires=expires, cert_serial=cert.serial, watch_apps=list(ipa.watch_apps))


def signed_path():
    """Куда пишется подписанная IPA. Задача всегда одна, файл удаляется после установки."""
    return state.path("signed.ipa")


def install(session, prepared, status):
    """Ставит подписанную IPA на iPhone и удаляет её."""
    try:
        services.install(session, prepared.ipa, status)
    except (services.ServiceError, OSError, Exception) as e:
        m = str(e).lower()
        if "maximum number of installed apps" in m or "maximum number of apps for free" in m:
            raise InstallError("С бесплатным Apple ID можно держать только 3 подписанных приложения. Удалите одно "
                               "и попробуйте снова.")
        if "applicationverificationfailed" in m:
            raise InstallError("iOS не приняла подпись приложения (%s). Попробуйте ещё раз." % e)
        raise InstallError("iOS не установила приложение (%s)." % e)
    finally:
        try:
            os.remove(prepared.ipa)
        except OSError:
            pass


# Что установщик помнит о поставленном приложении (installed.json):
# `ipa` нужен, чтобы подписать заново, если быстрое продление не сработает.
FIELDS = {"bundle_id": "", "original_id": "", "name": "", "version": "", "tag": "", "ipa": "", "team": "",
          "cert_serial": "", "expires": 0, "installed_at": 0}


class Installed:
    def __init__(self, **kw):
        for k, default in FIELDS.items():
            v = kw.get(k)
            ok = isinstance(v, int) and not isinstance(v, bool) if isinstance(default, int) else isinstance(v, str)
            setattr(self, k, v if ok else default)

    def json(self):
        return {k: getattr(self, k) for k in FIELDS}


def _registry():
    return state.path("installed.json")


def installed():
    try:
        with open(_registry(), "rb") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    return [Installed(**d) for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []


def remember(entry):
    save([e for e in installed() if e.bundle_id != entry.bundle_id] + [entry])


def save(entries):
    try:
        state.write_private(_registry(), json.dumps([e.json() for e in entries], indent=2))
    except OSError:
        pass


def now():
    return int(time.time())


def refresh_profile(ctx, session, sh, entry):
    """Быстрое продление, как в AltStore и SideStore. Если сертификат тот же,
    хватает нового профиля для App ID, его ставит misagent. Ничего не подписываем
    и не загружаем. Возвращает срок профиля, а InstallError объясняет, почему
    нужна полная переподпись.
    """
    if entry.cert_serial != sh.cert.serial:
        raise InstallError("it's signed with another certificate")
    app_id = next((a for a in sh.app_ids if a.identifier == entry.bundle_id), None)
    if app_id is None:
        raise InstallError("its App ID expired")
    try:
        profile = ctx.portal.profile(ctx.team.id, app_id)
    except portal_mod.PortalError as e:
        raise InstallError(str(e))
    p = bundle.profile_plist(profile)
    if not any(c == sh.cert.der for c in p.get("DeveloperCertificates") or []):
        raise InstallError("the new profile doesn't list its certificate")
    try:
        services.install_profile(session, profile)
    except services.ServiceError as e:
        raise InstallError(str(e))
    return _unix(p.get("ExpirationDate"))
