"""Launch the local RevivaX application."""

import argparse
import errno
import logging
import os
import sys
import webbrowser
from pathlib import Path
from threading import Thread, Timer

from waitress import create_server

from core import __version__
from core.runtime_paths import get_logs_dir, get_recovered_dir, get_runtime_root
from web.app import app, choose_folder, init_managers, resource_path

HOST = "127.0.0.1"
logger = logging.getLogger(__name__)


def setup_logging():
    log_dir = get_logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(log_dir / "revivax.log", encoding="utf-8", delay=True)]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=handlers,
    )


def create_local_server(port):
    for candidate in range(port, min(port + 100, 65536)):
        try:
            return create_server(app, host=HOST, port=candidate, threads=8)
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
    raise RuntimeError(f"No local port available starting at {port}.")


def open_desktop(url):
    if os.name != "nt":
        return False

    try:
        import webview
        from webview.platforms import winforms
    except ImportError:
        logger.info("Desktop window unavailable")
        return False

    if winforms.renderer != "edgechromium":
        logger.info("Microsoft Edge WebView2 Runtime unavailable")
        if getattr(sys, "frozen", False):
            from ctypes import windll

            windll.user32.MessageBoxW(
                None, "Microsoft Edge WebView2 Runtime is required.", "RevivaX", 0x10
            )
            return True
        return False

    from ctypes import windll

    windll.shell32.SetCurrentProcessExplicitAppUserModelID("INformigados.RevivaX")
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(
        "RevivaX", url, width=1200, height=800, min_size=(360, 480),
        maximized=True,
        background_color="#0b111b",
    )
    webview.start(
        gui="edgechromium",
        private_mode=False,
        storage_path=str(get_runtime_root() / "webview"),
        icon=resource_path("static/images/revivax.ico"),
    )
    return True


def main():
    parser = argparse.ArgumentParser(description="RevivaX - Sistema de recuperação de arquivos")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--port", type=int, default=5000, help="Porta local (padrão: 5000)")
    parser.add_argument("--no-browser", action="store_true", help="Inicia somente o servidor")
    parser.add_argument("--no-webview", action="store_true", help="Abre no navegador padrão")
    parser.add_argument("--debug", action="store_true", help="Inicia o servidor em modo de depuração")
    parser.add_argument("--choose-folder", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--folder-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.choose_folder:
        folder = choose_folder()
        if args.folder_result is not None:
            args.folder_result.write_text(folder, encoding="utf-8")
        else:
            print(folder)
        return
    if not 1 <= args.port <= 65535:
        parser.error("--port deve estar entre 1 e 65535")

    setup_logging()
    get_recovered_dir().mkdir(parents=True, exist_ok=True)

    from core.smartctl_setup import ensure_smartctl

    try:
        ensure_smartctl()
    except Exception:
        logger.exception("Não foi possível preparar o monitoramento SMART.")

    init_managers()
    server = create_local_server(args.port)
    url = f"http://{HOST}:{server.effective_port}/"
    logger.info("RevivaX %s | %s", __version__, url)

    if args.debug:
        port = int(server.effective_port)
        server.close()
        if not args.no_browser:
            opener = Timer(0.5, webbrowser.open_new_tab, args=(url,))
            opener.daemon = True
            opener.start()
        app.run(host=HOST, port=port, debug=True, threaded=True, use_reloader=False)
        return

    try:
        if args.no_browser:
            server.run()
        else:
            server_thread = Thread(target=server.run, name="revivax-http", daemon=True)
            server_thread.start()
            if args.no_webview or not open_desktop(url):
                webbrowser.open_new_tab(url)
                server_thread.join()
    finally:
        server.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        logger.exception("Não foi possível iniciar o RevivaX.")
        if getattr(sys, "frozen", False) and os.name == "nt":
            from ctypes import windll

            windll.user32.MessageBoxW(None, "Unable to start RevivaX. / Não foi possível iniciar o RevivaX.", "RevivaX", 0x10)
        sys.exit(1)
