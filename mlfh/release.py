"""Moonlight FH из последнего релиза simulaxx/moonlight-ios-fh.

Сначала спрашиваем GitHub API: он отдаёт ссылку на IPA и её SHA-256. API
пускает 60 запросов в час без входа, поэтому при отказе берём тег из
редиректа releases/latest и список файлов со страницы релиза, уже без
хеша. Если GitHub недоступен совсем, ставим копию, скачанную в прошлый раз.

Скачанная IPA лежит в ~/Documents/.moonlight-fh/downloads, рядом JSON с
тегом и хешем: тот же релиз второй раз не качается."""

import hashlib
import json
import os
import re

from . import APP_BUNDLE_ID, APP_REPOSITORY, VERSION, http, state
from .log import line as log
from .sign import bundle


# Адреса GitHub, в тестах подменяются на локальный сервер.
API = os.environ.get("MLFH_GITHUB_API", "https://api.github.com")
WEB = os.environ.get("MLFH_GITHUB", "https://github.com")


class ReleaseError(RuntimeError):
    pass


class Release:
    def __init__(self, tag, url, name, sha256=None):
        self.tag, self.url, self.name, self.sha256 = tag, url, name, sha256

    @property
    def version(self):
        return self.tag.lstrip("vV")

    def json(self):
        return {"tag": self.tag, "version": self.version, "url": self.url, "name": self.name,
                "sha256": self.sha256}


def client(timeout):
    return http.Client(timeout=timeout, user_agent="moonlight-fh-install/%s" % VERSION)


def host_of(url):
    rest = url.split("://", 1)[1] if "://" in url else url
    for sep in "/:?":
        rest = rest.split(sep, 1)[0]
    return rest or url


def pick_asset(assets):
    """IPA из списка файлов релиза. Если IPA несколько, берём ту, где в
    имени есть Moonlight."""
    ipas = [a for a in assets if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".ipa")
            and isinstance(a.get("browser_download_url"), str)]
    if not ipas:
        return None
    ipas.sort(key=lambda a: "moonlight" not in a["name"].lower())
    return ipas[0]


def from_api(doc):
    """Release из ответа /releases/latest."""
    if not isinstance(doc, dict) or not isinstance(doc.get("tag_name"), str):
        raise ReleaseError("GitHub ответил без тега релиза")
    asset = pick_asset(doc.get("assets") or [])
    if asset is None:
        raise ReleaseError("В релизе %s нет IPA" % doc["tag_name"])
    digest = asset.get("digest") if isinstance(asset.get("digest"), str) else ""
    sha = digest[len("sha256:"):].lower() if digest.startswith("sha256:") and len(digest) == 71 else None
    return Release(doc["tag_name"], asset["browser_download_url"], asset["name"], sha)


def tag_of(url):
    """"v2.0" из ".../releases/tag/v2.0"."""
    parts = url.split("?")[0].split("#")[0].split("/")
    for i, p in enumerate(parts[:-1]):
        if p == "tag" and i and parts[i - 1] == "releases" and parts[i + 1]:
            return parts[i + 1]
    return None


def from_page(tag, html):
    """Release со страницы файлов релиза (expanded_assets), без хеша."""
    prefix = "/%s/releases/download/%s/" % (APP_REPOSITORY, tag)
    names = [n for n in re.findall(r'href="%s([^"/?#]+)"' % re.escape(prefix), html) if n.lower().endswith(".ipa")]
    if not names:
        raise ReleaseError("На странице релиза %s нет IPA" % tag)
    names.sort(key=lambda n: "moonlight" not in n.lower())
    return Release(tag, WEB + prefix + names[0], names[0])


def latest():
    """Последний релиз, без скачивания."""
    errors = []
    try:
        r = client(20).get("%s/repos/%s/releases/latest" % (API, APP_REPOSITORY),
                           headers={"Accept": "application/vnd.github+json"})
        if r.ok:
            return from_api(r.json())
        r.read()
        errors.append("API GitHub ответил HTTP %d" % r.status)
    except (http.HttpError, ValueError, ReleaseError) as e:
        errors.append(str(e))
    try:
        c = client(20)
        r = c.head("%s/%s/releases/latest" % (WEB, APP_REPOSITORY), follow=False)
        r.read()
        tag = tag_of(r.headers.get("Location") or "")
        if not tag:
            raise ReleaseError("GitHub не назвал последний релиз (HTTP %d)" % r.status)
        page = c.get("%s/%s/releases/expanded_assets/%s" % (WEB, APP_REPOSITORY, tag))
        if not page.ok:
            page.read()
            raise ReleaseError("Страница релиза ответила HTTP %d" % page.status)
        return from_page(tag, page.text())
    except (http.HttpError, ReleaseError) as e:
        errors.append(str(e))
    log("release: %s" % "; ".join(errors))
    raise ReleaseError("Не удалось узнать последний релиз Moonlight FH (%s)." % "; ".join(errors))


def downloads_dir():
    return state.path("downloads")


def kept_path():
    return os.path.join(downloads_dir(), "Moonlight-FH.ipa")


def _info_path(ipa):
    return ipa[:-len(".ipa")] + ".json"


def kept(ipa=None):
    """Что лежит в скачанной копии ({tag, version, sha256, size}), пока файл целый."""
    ipa = ipa or kept_path()
    try:
        with open(_info_path(ipa), "rb") as f:
            k = json.load(f)
        if isinstance(k, dict) and os.path.getsize(ipa) == k.get("size"):
            return k
    except (OSError, ValueError):
        pass
    return None


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def fetch(url, dest, progress):
    """`url` в `dest` кусками по 4 МБ; размер и SHA-256."""
    try:
        r = client(20 * 60).get(url)
    except http.HttpError as e:
        raise ReleaseError("Не удалось скачать с %s: %s" % (host_of(url), e))
    if not r.ok:
        r.read()
        raise ReleaseError("%s ответил HTTP %d" % (host_of(url), r.status))
    total = r.content_length() or 0
    digest = hashlib.sha256()
    received = 0
    try:
        with open(dest, "wb") as f:
            pending, held = [], 0
            while True:
                piece = r.chunk()
                if not piece:
                    break
                digest.update(piece)
                received += len(piece)
                pending.append(piece)
                held += len(piece)
                if held >= 4 << 20:
                    f.write(b"".join(pending))
                    pending, held = [], 0
                progress(received, max(total, received))
            f.write(b"".join(pending))
    except http.HttpError as e:
        _remove(dest)
        raise ReleaseError("Загрузка оборвалась: %s" % e)
    except OSError as e:
        _remove(dest)
        raise ReleaseError("Не удалось сохранить файл: %s" % (e.strerror or e))
    if total and received != total:
        _remove(dest)
        raise ReleaseError("Загрузка остановилась на %d из %d байт." % (received, total))
    return received, digest.hexdigest()


def is_zip(path):
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"PK\x03\x04"
    except OSError:
        return False


def check_ipa(path):
    """IPA должна быть Moonlight FH: другой bundle ID не ставим."""
    try:
        peek = bundle.peek(path)
    except Exception as e:
        raise ReleaseError("Скачанный файл не читается как IPA (%s)." % e)
    if peek.id != APP_BUNDLE_ID:
        raise ReleaseError("В релизе лежит не Moonlight FH (%s)." % peek.id)
    return peek


def download(release, progress):
    """IPA релиза в kept_path(), если там лежит не она. Хеш сверяется, когда
    GitHub его дал."""
    dest = kept_path()
    k = kept(dest)
    if k and k.get("tag") == release.tag and (not release.sha256 or k.get("sha256") == release.sha256):
        log("release: %s уже скачан" % release.tag)
        return dest
    try:
        os.makedirs(downloads_dir(), exist_ok=True)
    except OSError as e:
        raise ReleaseError("Не удалось создать папку загрузок: %s" % e)
    part = dest[:-len(".ipa")] + ".part"
    size, sha = fetch(release.url, part, progress)
    if release.sha256 and release.sha256 != sha:
        _remove(part)
        raise ReleaseError("Скачанный файл не совпал с релизом по SHA-256, ставить его нельзя.")
    if not is_zip(part):
        _remove(part)
        raise ReleaseError("С %s пришла не IPA, а что-то другое." % host_of(release.url))
    try:
        peek = check_ipa(part)
    except ReleaseError:
        _remove(part)
        raise
    os.replace(part, dest)
    try:
        state.write_private(_info_path(dest), json.dumps({"tag": release.tag, "version": peek.version or release.version,
                                                          "sha256": sha, "size": size}, indent=2))
    except OSError:
        pass
    log("release: скачан %s (%d КБ)" % (release.tag, size // 1000))
    return dest


def version_numbers(text):
    """"2.0.1" как кортеж чисел; всё после первого нечислового куска отбрасывается."""
    out = []
    for part in str(text or "").strip().lstrip("vV").split("-")[0].split("."):
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        out.append(int(digits))
    return tuple(out)
