"""Browser transport for disposable legacy and package regression fixtures only."""
from contextlib import contextmanager
import fcntl
from http.client import HTTPException
import os
from pathlib import Path
import re
import signal
import socket
import sys
import threading
import time

SESSION_SOCKET = "session.sock"
SESSION_URL = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/#[A-Za-z0-9_-]{43}")


def browser_server(home, state, label):
    from hcm import server

    source = Path(server.__file__).resolve().parent
    preserved = ("index.html", "app.js", "style.css", "assignments.js")
    manager = os.environ.get("HCM_UI") != "preserved" or not all((source / name).is_file() for name in preserved)
    page, script = ("manager.html", "manager.js") if manager else ("index.html", "app.js")
    scripts = (script, "manager_assignments.js" if manager else "assignments.js")
    styles = ("manager.css", "manager_base.css") if manager else ("style.css",)
    assets = {"/": ((source / page).read_bytes(), "text/html")}
    for names, mime in ((scripts, "text/javascript"), (styles, "text/css")):
        assets.update({"/" + name: ((source / name).read_bytes(), mime) for name in names})

    class BrowserHandler(server.Handler):
        def do_GET(self):
            if self.path in assets and self.allowed():
                data, mime = assets[self.path]
                self.reply(200, data, mime + "; charset=utf-8")
            else:
                super().do_GET()

    return server.LocalServer(home, state, label, request_handler=BrowserHandler)


@contextmanager
def session_address(state):
    """Reach the private state directory by descriptor. Socket paths have a short length limit."""
    folder = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        yield f"/proc/self/fd/{folder}/{SESSION_SOCKET}"
    finally:
        os.close(folder)


@contextmanager
def session_handoff(state, url):
    """Give the live URL to the same user for as long as this process runs. Never store it."""
    from hcm import managed_files

    (state / SESSION_SOCKET).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        with session_address(state) as address:
            listener.bind(address)
        os.chmod(state / SESSION_SOCKET, 0o600)
        listener.listen(4)

        def answer():
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                with client:
                    try:
                        if managed_files.peer(client) == os.getuid():
                            client.settimeout(2)
                            client.sendall(url.encode("ascii"))
                    except OSError:
                        continue

        threading.Thread(target=answer, daemon=True).start()
        try:
            yield
        finally:
            (state / SESSION_SOCKET).unlink(missing_ok=True)


def live_session(state):
    """Ask the process holding the session lock for its URL."""
    from hcm import managed_files

    for _ in range(20):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client, session_address(state) as address:
                client.settimeout(2)
                client.connect(address)
                if managed_files.peer(client) != os.getuid():
                    break
                url = b""
                while block := client.recv(256):
                    url += block
                    if len(url) > 256:
                        break
                url = url.decode("ascii")
                if SESSION_URL.fullmatch(url):
                    return url
        except (OSError, UnicodeError):
            pass
        # The other process may still be starting.
        time.sleep(0.1)
    raise ValueError("Hermes Container Manager is already running but its session did not answer. "
                     "Close its terminal window, then open it again from the menu.")


def serve(home, state, label):
    from hcm import application_update, server

    def end(*_):
        raise KeyboardInterrupt

    for name in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(name, end)
    with browser_server(home, state, label) as app:
        try:
            if application_update.resume_upgrade(home, state, app.app_version):
                app.workflow = server.review_workflow(app, "upgrade")
        except (ValueError, OSError, RuntimeError, HTTPException, KeyError):
            app.workflow = {"stage": "inspect", "reason": "Inspect HCM and rescan after the package update."}
        url = f"http://{app.authority}/#{app.token}"
        with session_handoff(state, url):
            print(url, flush=True)
            app.serve_forever()
        if app.relaunch:
            return True
    return False


def goto_browser(page, address):
    """Authenticate only the disposable browser fixture, outside shipped assets."""
    page.add_init_script("""(() => {
        if (location.protocol !== 'http:' || location.hostname !== '127.0.0.1' ||
            window.fetch.hcmFixture) return;
        const key = 'hcm-fixture-session';
        let token = location.hash.slice(1);
        if (token) sessionStorage.setItem(key, token);
        else token = sessionStorage.getItem(key) || '';
        history.replaceState(null, '', location.pathname);
        const original = window.fetch.bind(window);
        window.fetch = (input, options = {}) => {
            const url = new URL(typeof input === 'string' ? input : input.url, location.href);
            if (url.origin !== location.origin || !url.pathname.startsWith('/api/')) {
                return original(input, options);
            }
            const headers = new Headers(options.headers);
            headers.set('X-HCM-Token', token);
            return original(input, { ...options, headers });
        };
        window.fetch.hcmFixture = true;
    })()""")
    return page.goto(address)


def main():
    source = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(source))
    from hcm.server import platform
    from hcm.workspace import private_directory

    label = platform(require_display=False)
    home = Path.home()
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
    private_directory(state)
    with (state / "session.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(live_session(state), flush=True)
            return 0
        try:
            restart = serve(home, state, label)
        except KeyboardInterrupt:
            return 0
    if restart:
        os.execv(sys.executable, [sys.executable, __file__, str(source)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
