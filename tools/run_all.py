"""Запуск продукта одной командой: API-сервер + Telegram-бот (+ HTTPS-туннель для Mini App).

    python -X utf8 tools/run_all.py                 # сервер и бот
    python -X utf8 tools/run_all.py --tunnel        # + https-туннель localhost.run, адрес Mini App подставится сам
    python -X utf8 tools/run_all.py --tunnel cloudflare   # туннель cloudflared (в России Cloudflare замедляется)
    python -X utf8 tools/run_all.py --no-bot        # только сервер (веб-демо и Mini App в браузере)

Настройки берутся из файла .env в корне проекта (образец — .env.example).
Mini App открывается в Telegram только по https; для показа с ноутбука нужен туннель
(cloudflared: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/),
на постоянном сервере — свой домен с сертификатом.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass


def wait_http(url: str, timeout: float = 300) -> bool:
    t = time.time()
    while time.time() - t < timeout:
        try:
            urllib.request.urlopen(url, timeout=5)
            return True
        except Exception:      # noqa: BLE001 — ждём, пока сервер поднимется
            time.sleep(2)
    return False


PAGES_URL = os.environ.get("SF_PAGES_URL", "https://abdurahman06.github.io/SearchFast/")
PAGES_BUILD = ROOT / "data" / "gh-pages"


def publish_pages(api_url: str, alt: list[str] | None = None) -> bool:
    """Публикует Mini App на GitHub Pages (ветка gh-pages, одна перезаписываемая версия) вместе с api.json —
    текущим адресом сервера за туннелем. У Mini App адрес постоянный, меняется только api.json."""
    import json
    from datetime import datetime, timezone
    static = ROOT / "searchfast" / "static"
    if PAGES_BUILD.exists():
        shutil.rmtree(PAGES_BUILD)
    (PAGES_BUILD / "static").mkdir(parents=True)
    shutil.copy(static / "app.html", PAGES_BUILD / "index.html")
    shutil.copy(static / "telegram-web-app.js", PAGES_BUILD / "static" / "telegram-web-app.js")
    shutil.copytree(static / "fonts", PAGES_BUILD / "static" / "fonts")
    shutil.copytree(static / "img", PAGES_BUILD / "static" / "img")
    (PAGES_BUILD / ".nojekyll").write_text("")
    (PAGES_BUILD / "api.json").write_text(json.dumps(
        {"api": api_url, "alt": alt or [], "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}),
        encoding="utf-8")
    remote = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                            capture_output=True, text=True).stdout.strip()
    git = ["git", "-C", str(PAGES_BUILD), "-c", "user.name=SearchFast", "-c",
           "user.email=Abdurahman06@users.noreply.github.com"]
    try:
        for cmd in (["init", "-q", "-b", "gh-pages"], ["add", "-A"],
                    ["commit", "-q", "-m", "Mini App и адрес сервера (публикуется автоматически)"],
                    ["push", "-q", "-f", remote, "gh-pages"]):
            subprocess.run(git + cmd, check=True, capture_output=True, timeout=120)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        err = getattr(e, "stderr", b"") or b""
        print("GitHub Pages: не опубликовано —", err.decode("utf-8", "replace").strip()[:200], flush=True)
        return False


def start_serveo(port: int) -> tuple[subprocess.Popen, str]:
    """Туннель serveo.net через ssh. С зарегистрированным ключом и SF_SERVEO_NAME адрес постоянный:
    https://<имя>.serveo.net (регистрация ключа — один раз, через Google/GitHub на console.serveo.net)."""
    name = os.environ.get("SF_SERVEO_NAME", "").strip()
    remote = f"{name}:80:127.0.0.1:{port}" if name else f"80:127.0.0.1:{port}"
    p = subprocess.Popen(["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=20",
                          "-o", "ExitOnForwardFailure=yes", "-R", remote, "serveo.net"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    t = time.time()
    while time.time() - t < 40:
        line = p.stdout.readline()
        if "register your SSH public key" in (line or ""):
            print("serveo: имя не закреплено — ключ не зарегистрирован, беру случайный адрес", flush=True)
        m = re.search(r"https://[a-z0-9.-]+\.(?:serveo\.net|serveousercontent\.com)", line or "", re.I)
        if m:
            return p, m.group(0)
    p.kill()
    raise SystemExit("Туннель serveo не поднялся")


def start_lhr(port: int) -> tuple[subprocess.Popen, str]:
    """Туннель localhost.run через ssh (не Cloudflare: соединения с Cloudflare в России замедляются)."""
    p = subprocess.Popen(["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30",
                          "-o", "ExitOnForwardFailure=yes", "-R", f"80:127.0.0.1:{port}", "nokey@localhost.run", "--", "--output", "json"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    t = time.time()
    while time.time() - t < 60:
        line = p.stdout.readline()
        m = re.search(r"https://[a-z0-9.-]+\.lhr\.life", line or "")
        if m:
            return p, m.group(0)
    p.kill()
    raise SystemExit("Туннель localhost.run не поднялся за минуту")


def start_tunnel(port: int) -> tuple[subprocess.Popen, str]:
    exe = shutil.which("cloudflared") or str(ROOT / "tools" / ("cloudflared.exe" if os.name == "nt" else "cloudflared"))
    if not Path(exe).exists() and not shutil.which(exe):
        raise SystemExit("Не найден cloudflared: скачайте его и положите в tools/ или в PATH")
    p = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    t = time.time()
    while time.time() - t < 60:
        line = p.stdout.readline()
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line or "")
        if m:
            return p, m.group(0)
    p.kill()
    raise SystemExit("Туннель не поднялся за минуту")


def main() -> int:
    ap = argparse.ArgumentParser(description="Сервер SearchFast + Telegram-бот")
    ap.add_argument("--port", type=int, default=8771)
    ap.add_argument("--tunnel", nargs="?", const="auto", choices=["auto", "serveo", "lhr", "cloudflare"],
                    help="https-туннель для Mini App: auto (serveo, при сбое localhost.run), serveo, lhr или cloudflare")
    ap.add_argument("--no-bot", action="store_true")
    ap.add_argument("--pages", action="store_true",
                    help="Mini App с постоянного адреса GitHub Pages; адрес сервера публикуется в api.json")
    args = ap.parse_args()
    load_env()
    env = {**os.environ, "PYTHONUTF8": "1", "SF_DEMO_WARMUP": "1",
           "HF_HOME": os.environ.get("HF_HOME", str(ROOT / "data" / "models"))}
    server: subprocess.Popen | None = None
    bot: subprocess.Popen | None = None

    def log(msg: str) -> None:
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    pending = {"urls": None, "at": 0.0}      # адреса для api.json, которые не удалось отправить на GitHub
    # В режиме --pages с туннелем auto держим ДВА независимых туннеля (serveo и localhost.run):
    # бесплатные туннели обрываются примерно раз в 10–12 минут, но в разное время, и Mini App
    # мгновенно переключается на живой, не дожидаясь обновления api.json на GitHub Pages.
    multi = bool(args.pages and args.tunnel == "auto")
    # два serveo со сдвигом в 6 минут (обрываются ~через 12 минут после старта — не одновременно)
    # и localhost.run последним запасным (бывает медленным)
    kinds = ["serveo", "serveo2", "lhr"] if multi else [args.tunnel or "auto"]
    tunnels: dict[str, dict] = {}            # вид → {"proc", "url", "misses", "checked"}

    def start_kind(kind: str) -> bool:
        for attempt in range(1, 4):
            k = {"auto": "serveo" if attempt % 2 else "lhr", "serveo2": "serveo"}.get(kind, kind)
            try:
                proc, url = {"serveo": start_serveo, "lhr": start_lhr, "cloudflare": start_tunnel}[k](args.port)
                tunnels[kind] = {"proc": proc, "url": url, "misses": 0, "checked": time.time()}
                log(f"туннель {k}: {url}")
                return True
            except SystemExit as e:
                log(f"туннель {k}: {e}; попытка {attempt} из 3")
                time.sleep(5 * attempt)
        tunnels.pop(kind, None)
        return False

    def live_urls() -> list[str]:
        return [tunnels[k]["url"] for k in kinds if k in tunnels]

    def announce() -> None:
        urls = live_urls()
        if not urls:
            return
        if args.pages:
            env["SF_WEBAPP_URL"] = PAGES_URL
            ok = publish_pages(urls[0], urls[1:])
            pending["urls"] = None if ok else urls
            log(f"Mini App: {PAGES_URL} (серверы: {', '.join(urls)}" + (", api.json обновлён)" if ok else ", api.json будет отправлен повторно)"))
        else:
            env["SF_WEBAPP_URL"] = urls[0] + "/app"
            log(f"Mini App: {env['SF_WEBAPP_URL']}")

    def up_tunnel() -> None:
        for k in kinds:
            if k == "serveo2":                  # второй serveo — через 6 минут, чтобы обрывы не совпадали
                pending["retry_serveo2"] = time.time() + 300
                continue
            start_kind(k)
        if not tunnels:
            raise SystemExit("Туннель не поднимается — проверьте интернет")
        announce()

    def up_bot() -> None:
        nonlocal bot
        bot = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "searchfast.bot.main"], cwd=ROOT, env=env)
        log("бот запущен")

    def stop(p: subprocess.Popen | None) -> None:
        if p is None or p.poll() is not None:
            return
        p.send_signal(signal.SIGINT) if os.name != "nt" else p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()

    def tunnel_alive(url: str) -> bool:
        try:
            urllib.request.urlopen(url + "/api/status", timeout=20)
            return True
        except Exception:      # noqa: BLE001
            return False

    try:
        server = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "uvicorn", "searchfast.web:app",
                                   "--host", "127.0.0.1", "--port", str(args.port)], cwd=ROOT, env=env)
        log(f"Сервер: http://127.0.0.1:{args.port}/app — загружаю модели и индекс (до минуты)…")
        if not wait_http(f"http://127.0.0.1:{args.port}/api/status"):
            raise SystemExit("Сервер не ответил за 5 минут")
        log(f"Сервер готов. Описание API: http://127.0.0.1:{args.port}/docs")
        if args.tunnel:
            up_tunnel()
        if not args.no_bot:
            if not env.get("SF_BOT_TOKEN"):
                raise SystemExit("Нет SF_BOT_TOKEN в .env — бот не запущен (сервер можно запустить с --no-bot)")
            env["SF_API_URL"] = f"http://127.0.0.1:{args.port}"
            up_bot()
        log("Работаю. Остановка — Ctrl+C. Упавший туннель или бот перезапускаются сами.")
        # надзор: бесплатный туннель время от времени обрывается — поднимаем новый и
        # перезапускаем бота, чтобы кнопка «Каталог» вела на новый адрес
        while True:
            time.sleep(2)
            if server.poll() is not None:
                log("сервер остановился — выхожу")
                return 1
            if args.tunnel:
                changed = False
                for k in kinds:
                    t = tunnels.get(k)
                    if t is None:                       # не поднялся раньше — пробуем раз в минуту
                        if time.time() - pending.get("retry_" + k, 0) > 60:
                            pending["retry_" + k] = time.time()
                            changed |= start_kind(k)
                        continue
                    dead = t["proc"].poll() is not None
                    if not dead and time.time() - t["checked"] > 45:
                        t["checked"] = time.time()
                        t["misses"] = 0 if tunnel_alive(t["url"]) else t["misses"] + 1
                        dead = t["misses"] >= 2
                    if dead:
                        log(f"туннель {t['url']} оборвался — поднимаю новый")
                        stop(t["proc"])
                        tunnels.pop(k, None)
                        start_kind(k)
                        changed = True
                if changed:
                    before = env.get("SF_WEBAPP_URL")
                    announce()
                    if bot is not None and env.get("SF_WEBAPP_URL") != before:   # адрес Mini App изменился
                        stop(bot)
                        up_bot()
            if pending["urls"] and time.time() - pending["at"] > 60:
                pending["at"] = time.time()
                if publish_pages(pending["urls"][0], pending["urls"][1:]):
                    log(f"api.json отправлен: {', '.join(pending['urls'])}")
                    pending["urls"] = None
            if bot is not None and bot.poll() is not None:
                log("бот остановился — перезапускаю через 5 с")
                time.sleep(5)
                up_bot()
    except KeyboardInterrupt:
        return 0
    finally:
        for p in [bot, server] + [t["proc"] for t in tunnels.values()]:
            stop(p)

if __name__ == "__main__":
    raise SystemExit(main())
