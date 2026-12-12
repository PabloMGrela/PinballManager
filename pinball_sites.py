#!/usr/bin/env python3
"""Logged-in downloads from VPUniverse (Invision Community 4) and VPForums (IP.Board 3).

The user's own credentials are stored locally in credentials.json (mode 600) and the
session cookies in cache/cookies.txt (mode 600). Nothing is sent anywhere except to
the site the credentials belong to.

CLI (para pruebas):
    python3 pinball_sites.py --status
    python3 pinball_sites.py --login VPUniverse
    python3 pinball_sites.py --download URL [--dest DIR]
"""

from __future__ import annotations

import html as html_lib
import http.cookiejar
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
CRED_FILE = APP_DIR / "credentials.json"
COOKIE_FILE = APP_DIR / "cache" / "cookies.txt"

# Browser-like UA: both sites sit behind Cloudflare, which rejects odd user agents.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
HTTP_TIMEOUT = 60
MAX_STEPS = 15
MAX_WAIT_SECONDS = 120

Log = Callable[[str], None]
Progress = Optional[Callable[[int, int], None]]


class SiteError(RuntimeError):
    pass


class MissingCredentials(SiteError):
    def __init__(self, site: str) -> None:
        super().__init__(f"Faltan el usuario y la contraseña de {site}.")
        self.site = site


class LoginFailed(SiteError):
    pass


# ---------------------------------------------------------------------------
# Credentials (local file, chmod 600)
# ---------------------------------------------------------------------------

def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def load_credentials() -> Dict[str, Dict[str, str]]:
    try:
        data = json.loads(CRED_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                str(k): {"user": str(v.get("user", "")), "password": str(v.get("password", ""))}
                for k, v in data.items()
                if isinstance(v, dict)
            }
    except (OSError, ValueError):
        pass
    return {}


def save_credentials(creds: Dict[str, Dict[str, str]]) -> None:
    clean = {k: v for k, v in creds.items() if v.get("user") and v.get("password")}
    _write_private(CRED_FILE, json.dumps(clean, indent=2))


def has_credentials(site: str) -> bool:
    c = load_credentials().get(site, {})
    return bool(c.get("user") and c.get("password"))


# ---------------------------------------------------------------------------
# HTTP session with persistent cookies
# ---------------------------------------------------------------------------

class _Http:
    def __init__(self) -> None:
        self.jar = http.cookiejar.MozillaCookieJar(str(COOKIE_FILE))
        try:
            if COOKIE_FILE.is_file():
                self.jar.load(ignore_discard=True, ignore_expires=False)
        except (OSError, http.cookiejar.LoadError):
            pass
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.lock = threading.Lock()

    def save(self) -> None:
        with self.lock:
            COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
            self.jar.save(ignore_discard=True, ignore_expires=False)
            os.chmod(COOKIE_FILE, 0o600)

    def clear(self, domain: str) -> None:
        with self.lock:
            for c in list(self.jar):
                if c.domain.lstrip(".").endswith(domain):
                    self.jar.clear(c.domain, c.path, c.name)

    def open(self, url: str, data: Optional[Dict[str, str]] = None, referer: str = ""):
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.8,en;q=0.6",
        }
        if referer:
            headers["Referer"] = referer
        body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            return self.opener.open(req, timeout=HTTP_TIMEOUT)
        except urllib.error.HTTPError as exc:
            # 403 pages still carry useful HTML (login prompts, "no permission"...).
            if exc.code in (401, 403):
                return exc
            raise

    def text(self, url: str, data: Optional[Dict[str, str]] = None, referer: str = "") -> Tuple[str, str]:
        resp = self.open(url, data, referer)
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace"), (resp.geturl() or url)


_HTTP: Optional[_Http] = None


def _http() -> _Http:
    global _HTTP
    if _HTTP is None:
        _HTTP = _Http()
    return _HTTP


def _is_html(resp) -> bool:
    ctype = str(resp.headers.get("Content-Type") or "").lower()
    return "text/html" in ctype or "application/xhtml" in ctype or "application/json" in ctype


def _hrefs(page: str) -> List[str]:
    out = []
    for m in re.finditer(r"""href\s*=\s*(["'])(.*?)\1""", page, flags=re.IGNORECASE | re.DOTALL):
        out.append(html_lib.unescape(m.group(2)).strip())
    return out


def _form_value(page: str, name: str) -> str:
    m = re.search(
        r"""<input[^>]*name\s*=\s*["']%s["'][^>]*value\s*=\s*["']([^"']*)["']""" % re.escape(name),
        page,
        flags=re.IGNORECASE,
    )
    return html_lib.unescape(m.group(1)) if m else ""


def _error_text(page: str) -> str:
    # <noscript> carries a generic "Javascript Disabled" error on every IP.Board page.
    page = re.sub(r"<noscript>.*?</noscript>", " ", page, flags=re.IGNORECASE | re.DOTALL)
    for pat in (
        r"""class=["'][^"']*ipsMessage_error[^"']*["'][^>]*>(.*?)</""",
        r"""class=["'][^"']*message error[^"']*["'][^>]*>(.*?)</""",
        r"""<p class=["']ipsType_reset ipsType_large["'][^>]*>(.*?)</p>""",
    ):
        m = re.search(pat, page, flags=re.IGNORECASE | re.DOTALL)
        if m:
            txt = re.sub(r"<[^>]+>", " ", m.group(1))
            txt = re.sub(r"\s+", " ", html_lib.unescape(txt)).strip()
            if txt:
                return txt[:300]
    return ""


# ---------------------------------------------------------------------------
# Site clients
# ---------------------------------------------------------------------------

class SiteClient:
    name = ""
    domain = ""

    def __init__(self) -> None:
        self.http = _http()

    # --- to override ---
    def logged_in(self, page: str) -> bool:
        raise NotImplementedError

    def shows_login_form(self, page: str) -> bool:
        raise NotImplementedError

    def _do_login(self, user: str, password: str) -> None:
        raise NotImplementedError

    def first_download_links(self, page: str, page_url: str) -> List[str]:
        raise NotImplementedError

    def next_download_links(self, page: str, url: str) -> List[str]:
        raise NotImplementedError

    def test_url(self) -> str:
        return f"https://{self.domain}/"

    # --- shared logic ---
    def handles(self, url: str) -> bool:
        host = (urllib.parse.urlparse(url).netloc or "").lower()
        return host.endswith(self.domain)

    def login(self, log: Log = print) -> None:
        cred = load_credentials().get(self.name, {})
        user, password = cred.get("user", ""), cred.get("password", "")
        if not (user and password):
            raise MissingCredentials(self.name)
        log(f"Iniciando sesión en {self.name} como {user}...")
        self.http.clear(self.domain)
        self._do_login(user, password)
        self.http.save()
        log(f"Sesión iniciada en {self.name}.")

    def check_session(self, log: Log = print) -> bool:
        page, _ = self.http.text(self.test_url())
        return self.logged_in(page)

    def get_page(self, url: str, log: Log = print) -> Tuple[str, str]:
        page, final = self.http.text(url)
        if not self.logged_in(page):
            self.login(log)
            page, final = self.http.text(url)
            if not self.logged_in(page):
                raise LoginFailed(f"{self.name}: la sesión no se mantiene tras iniciar sesión.")
        return page, final

    def download(self, page_url: str, dest_dir: Path, *, progress: Progress = None, log: Log = print) -> List[Path]:
        """Download every file offered on a site's file page into dest_dir."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        page, final = self.get_page(page_url, log)
        queue = self.first_download_links(page, final)
        if not queue:
            err = _error_text(page)
            raise SiteError(
                f"No encuentro el botón de descarga en {self.name}."
                + (f" La web dice: {err}" if err else " ¿Quizá el archivo fue retirado o tu cuenta no tiene permiso?")
            )

        seen: set = set()
        files: List[Path] = []
        relogged = False
        steps = 0
        referer = final
        while queue and steps < MAX_STEPS:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            steps += 1
            resp = self.http.open(url, referer=referer)
            if not _is_html(resp):
                files.append(_stream_to_file(resp, url, dest_dir, progress, log))
                continue

            raw = resp.read()
            body = raw.decode(resp.headers.get_content_charset() or "utf-8", errors="replace")

            wait = _wait_seconds(body)
            if wait:
                wait = min(wait, MAX_WAIT_SECONDS)
                log(f"{self.name} pide esperar {wait} s antes de descargar...")
                time.sleep(wait + 1)
                seen.discard(url)
                queue.insert(0, url)
                continue

            if self.shows_login_form(body) and not self.logged_in(body):
                if relogged:
                    raise LoginFailed(f"{self.name} sigue pidiendo iniciar sesión.")
                relogged = True
                self.login(log)
                seen.discard(url)
                queue.insert(0, url)
                continue

            nxt = [u for u in self.next_download_links(body, url) if u not in seen]
            if not nxt and not files:
                err = _error_text(body)
                raise SiteError(f"{self.name} no entregó el archivo." + (f" La web dice: {err}" if err else ""))
            queue = nxt + queue
            referer = url

        if not files:
            raise SiteError(f"{self.name}: no se descargó ningún archivo.")
        self.http.save()
        return files


class VPUniverse(SiteClient):
    """Invision Community 4."""

    name = "VPUniverse"
    domain = "vpuniverse.com"

    def logged_in(self, page: str) -> bool:
        return ("do=logout" in page) or ('id="elUserLink"' in page) or ("id='elUserLink'" in page)

    def shows_login_form(self, page: str) -> bool:
        return "_processLogin" in page

    def _do_login(self, user: str, password: str) -> None:
        login_url = "https://vpuniverse.com/login/"
        page, _ = self.http.text(login_url)
        csrf = _form_value(page, "csrfKey")
        if not csrf:
            raise LoginFailed("VPUniverse: no se pudo leer el formulario de login (¿Cloudflare?).")
        page, _ = self.http.text(
            login_url,
            {
                "csrfKey": csrf,
                "auth": user,
                "password": password,
                "remember_me": "1",
                "_processLogin": "usernamepassword",
            },
            referer=login_url,
        )
        if self.logged_in(page):
            return
        low = page.lower()
        if "mfa" in low and ("verification" in low or "two" in low or "authenticat" in low):
            raise LoginFailed("VPUniverse pide verificación en dos pasos (2FA): desactívala o descarga en el navegador.")
        err = _error_text(page)
        raise LoginFailed("VPUniverse rechazó el login." + (f" {err}" if err else " Revisa usuario y contraseña."))

    @staticmethod
    def _is_dl(u: str) -> bool:
        q = urllib.parse.urlparse(u).query
        params = urllib.parse.parse_qs(q)
        return "/files/file/" in u and params.get("do") == ["download"] and "version" not in params

    def first_download_links(self, page: str, page_url: str) -> List[str]:
        out: List[str] = []
        for u in _hrefs(page):
            u = urllib.parse.urljoin(page_url, u)
            if self._is_dl(u) and u not in out:
                out.append(u)
        # The plain "?do=download&csrfKey=" button first; specific r= links after.
        out.sort(key=lambda u: ("r=" in u, "confirm=" in u))
        return out[:1] if out else []

    def next_download_links(self, page: str, url: str) -> List[str]:
        out: List[str] = []
        stripped = page.strip()
        if stripped.startswith("{"):
            try:
                data = json.loads(stripped)
                if isinstance(data, dict) and isinstance(data.get("redirect"), str):
                    return [data["redirect"]]
            except ValueError:
                pass
        for u in _hrefs(page):
            u = urllib.parse.urljoin(url, u)
            if not self._is_dl(u) or u in out:
                continue
            q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
            if "r" in q or "confirm" in q:
                out.append(u)
        return out


class VPForums(SiteClient):
    """IP.Board 3 + IP.Downloads."""

    name = "VPForums"
    domain = "vpforums.org"

    def test_url(self) -> str:
        return "https://www.vpforums.org/index.php"

    def logged_in(self, page: str) -> bool:
        return ("do=logout" in page) or ("do=logout" in page.replace("&amp;", "&"))

    def shows_login_form(self, page: str) -> bool:
        return "ips_password" in page

    def _do_login(self, user: str, password: str) -> None:
        login_url = "https://www.vpforums.org/index.php?app=core&module=global&section=login"
        page, _ = self.http.text(login_url)
        auth_key = _form_value(page, "auth_key")
        action = ""
        m = re.search(r"""<form[^>]*action=["']([^"']*section=login[^"']*do=process[^"']*)["']""", page)
        if m:
            action = html_lib.unescape(m.group(1))
        if not (auth_key and action):
            raise LoginFailed("VPForums: no se pudo leer el formulario de login (¿Cloudflare?).")
        page, _ = self.http.text(
            action,
            {
                "auth_key": auth_key,
                "referer": "https://www.vpforums.org/index.php",
                "ips_username": user,
                "ips_password": password,
                "rememberMe": "1",
            },
            referer=login_url,
        )
        if self.logged_in(page) or self.check_session():
            return
        err = _error_text(page)
        hint = ""
        if "@" in user:
            hint = " VPForums pide el NOMBRE DE USUARIO (el que se ve en el foro), no el email."
        raise LoginFailed("VPForums rechazó el login." + (f" {err}" if err else " Revisa usuario y contraseña.") + hint)

    @staticmethod
    def _params(u: str) -> Dict[str, List[str]]:
        return urllib.parse.parse_qs(urllib.parse.urlparse(u).query)

    def first_download_links(self, page: str, page_url: str) -> List[str]:
        out: List[str] = []
        for u in _hrefs(page):
            u = urllib.parse.urljoin(page_url, u)
            p = self._params(u)
            if p.get("app") == ["downloads"] and p.get("section") == ["download"] and p.get("do") == ["confirm_download"]:
                if u not in out:
                    out.append(u)
        return out[:1]

    def next_download_links(self, page: str, url: str) -> List[str]:
        out: List[str] = []
        for u in _hrefs(page):
            u = urllib.parse.urljoin(url, u)
            p = self._params(u)
            if p.get("app") != ["downloads"] or p.get("section") != ["download"]:
                continue
            if p.get("do", [""])[0] in ("version_download",):
                continue
            if u not in out:
                out.append(u)
        return out


CLIENTS: Dict[str, SiteClient] = {}


def client_for_site(site: str) -> Optional[SiteClient]:
    for cls in (VPUniverse, VPForums):
        if cls.name == site:
            if site not in CLIENTS:
                CLIENTS[site] = cls()
            return CLIENTS[site]
    return None


def client_for_url(url: str) -> Optional[SiteClient]:
    for cls in (VPUniverse, VPForums):
        c = client_for_site(cls.name)
        if c is not None and c.handles(url):
            return c
    return None


SUPPORTED_SITES = (VPUniverse.name, VPForums.name)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _wait_seconds(page: str) -> int:
    stripped = page.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and str(data.get("download", "")).isdigit():
                return int(data["download"])
        except ValueError:
            pass
    for pat in (
        r"""data-(?:ips)?(?:download)?wait\s*=\s*["'](\d+)["']""",
        r"""data-role=["']downloadCounter["'][^>]*>\s*(\d+)""",
        r"""data-secondsleft=["'](\d+)["']""",
    ):
        m = re.search(pat, page, flags=re.IGNORECASE)
        if m and 0 < int(m.group(1)) <= 600:
            return int(m.group(1))
    return 0


def _filename(url: str, headers) -> str:
    cd = str(headers.get("Content-Disposition") or "")
    # RFC 5987: filename*=<charset>''<pct-encoded> (VPForums sends iso-8859-1)
    m = re.search(r"filename\*\s*=\s*([A-Za-z0-9_\-]+)'[^']*'([^;\r\n]+)", cd)
    if m:
        try:
            name = urllib.parse.unquote(m.group(2).strip().strip('"'), encoding=m.group(1))
        except LookupError:
            name = urllib.parse.unquote(m.group(2).strip().strip('"'))
    else:
        m = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', cd, flags=re.IGNORECASE)
        name = urllib.parse.unquote(m.group(1).strip()) if m else ""
    if not name:
        name = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).name
    # IPS stores files as "name.ext.<hash>" — strip the storage hash.
    name = re.sub(r"\.([A-Za-z0-9]{2,9})\.[0-9a-f]{32}$", r".\1", name)
    name = Path(name).name.replace("/", "_").strip() or "descarga.bin"
    return name


def _stream_to_file(resp, url: str, dest_dir: Path, progress: Progress, log: Log) -> Path:
    total = int(resp.headers.get("Content-Length") or 0)
    name = _filename(resp.geturl() or url, resp.headers)
    out = dest_dir / name
    n = 1
    while out.exists():
        out = dest_dir / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    tmp = out.with_name(f".{out.name}.part")
    log(f"Descargando {name}" + (f" ({total / 1048576:.1f} MB)" if total else "") + "...")
    done = 0
    try:
        with tmp.open("wb") as fh:
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink()
    log(f"Descargado {out.name} ({done / 1048576:.1f} MB)")
    return out


def download_from_url(url: str, dest_dir: Path, *, progress: Progress = None, log: Log = print) -> List[Path]:
    c = client_for_url(url)
    if c is None:
        raise SiteError(f"Web no soportada para descarga con sesión: {url}")
    return c.download(url, dest_dir, progress=progress, log=log)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _main(argv: List[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Descargas con sesión de VPUniverse / VPForums")
    ap.add_argument("--status", action="store_true", help="Muestra qué cuentas hay guardadas y si la sesión sigue activa")
    ap.add_argument("--login", metavar="WEB", help="Fuerza login: VPUniverse o VPForums")
    ap.add_argument("--download", metavar="URL", help="Descarga los archivos de la ficha indicada")
    ap.add_argument("--dest", default=str(Path.home() / "Downloads"), help="Carpeta destino (por defecto ~/Downloads)")
    a = ap.parse_args(argv)

    if a.status:
        for site in SUPPORTED_SITES:
            c = client_for_site(site)
            cred = has_credentials(site)
            try:
                ok = c.check_session() if c else False
            except Exception as exc:  # noqa: BLE001
                ok = False
                print(f"  ({site}: {exc})")
            print(f"{site}: credenciales {'sí' if cred else 'no'} · sesión {'activa' if ok else 'no activa'}")
    if a.login:
        c = client_for_site(a.login)
        if c is None:
            print(f"Web desconocida: {a.login}")
            return 2
        c.login()
        print("Sesión verificada:", "OK" if c.check_session() else "NO")
    if a.download:
        def prog(done: int, total: int) -> None:
            if total:
                print(f"\r  {done / 1048576:.1f}/{total / 1048576:.1f} MB", end="", flush=True)

        files = download_from_url(a.download, Path(a.dest), progress=prog)
        print()
        for f in files:
            print("  ->", f)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(_main(sys.argv[1:]))
    except SiteError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)
