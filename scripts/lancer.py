"""Lance toute l'application dans UN terminal : API (8000), assistante vocale / WhatsApp (8002), application web (8501).

    LANCER.bat     ou     .\\run.ps1 tout     ou     make tout            Ctrl+C arrête tout.

Une ancienne version de MaintiDoc restée ouverte est arrêtée ; si un port reste occupé, le suivant est utilisé. Un service
qui s'arrête est relancé (3 fois au plus). Seule l'application est indispensable : si l'assistante vocale ne
démarre pas, l'application s'ouvre quand même. Journaux : data/logs/.
L'accès de l'assistante depuis un téléphone du même Wi-Fi est activé (WHATSAPP_PHONE_ACCESS=false pour l'interdire).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "data" / "logs"
PY = sys.executable
API, VOICE, WEB = "API", "Assistante vocale", "Application web"
START_S = 180
# morceaux de ligne de commande qui identifient NOS programmes (toutes versions de MaintiDoc)
OURS = ("maintidoc.api.main:app", "frontends.whatsapp.server", "frontends.telegram_bot", "streamlit_app.py", "maintidoc.mcp_server")


def services(ports: dict[str, int]) -> list[tuple[str, str, list[str]]]:
    """(nom, page de contrôle, commande)"""
    return [
        (API, "/health", [PY, "-m", "uvicorn", "maintidoc.api.main:app", "--port", str(ports[API])]),
        (VOICE, "/assistante", [PY, "-m", "frontends.whatsapp.server"]),
        (WEB, "/_stcore/health", [PY, "-m", "streamlit", "run", "app/streamlit_app.py", "--server.port",
                                  str(ports[WEB]), "--server.headless", "true", "--browser.gatherUsageStats", "false"]),
    ]


def stop_old_versions() -> int:
    """Arrête les programmes MaintiDoc oubliés dans un autre terminal ou un autre dossier (et rien d'autre)."""
    import psutil

    mine = {os.getpid(), *(p.pid for p in psutil.Process().parents())}
    found = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        name, cmd = (p.info["name"] or "").lower(), " ".join(p.info["cmdline"] or []).replace("\\", "/")
        is_launcher = cmd.rstrip().endswith(("scripts/lancer.py", "scripts/lancer.py --sans-navigateur"))
        if p.info["pid"] not in mine and name.startswith("python") and (is_launcher or any(o in cmd for o in OURS)):
            found.append((not is_launcher, p))
    for _, p in sorted(found, key=lambda x: x[0]):  # l'ancien lanceur d'abord : il relancerait ses services
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs([p for _, p in found], timeout=8)
    return len(found)


def log_path(name: str) -> Path:
    return LOGS / f"lancer_{name.split()[0].lower()}.log"


def healthy(port: int, path: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # jamais de proxy pour la machine locale
    try:
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket() as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def choose_port(preferred: int) -> int:
    return next(p for p in range(preferred, preferred + 100, 10) if free(p))


def tail(name: str, n: int = 15) -> str:
    try:
        return "\n".join(log_path(name).read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def start(name: str, cmd: list[str], env: dict) -> subprocess.Popen:
    with open(log_path(name), "ab") as out:
        return subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)


def show_telegram(port: int, wait_s: float = 15) -> None:
    """Affiche l'état du bot Telegram, démarré par le serveur de l'assistante."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline, bot = time.monotonic() + wait_s, None
    while time.monotonic() < deadline:
        try:
            with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as r:
                bot = json.load(r).get("telegram")
        except (OSError, ValueError):
            return
        if bot is None:
            print("[INFO] Telegram : pas encore de bot. Pour l'ajouter : TELEGRAM.bat (ou make telegram)", flush=True)
            return
        if bot["nom"]:
            print(f"[OK] Telegram : https://t.me/{bot['nom']}  (dans l'application : « Relier Telegram »)", flush=True)
            return
        time.sleep(0.5)
    print(f"[ATTENTION] Telegram : {bot['etat'] if bot else 'pas de réponse'}. Le reste fonctionne.", flush=True)


def connect_whatsapp(port: int):
    """Vrai numéro : tunnel + webhook. Une panne de Meta ou d'Internet n'empêche jamais l'application de fonctionner."""
    sys.path.insert(0, str(ROOT))
    from frontends.whatsapp import connect
    from maintidoc.config import get_settings

    get_settings()  # charge .env
    if not connect.configured():
        return None
    print("[...] WhatsApp : connexion du vrai numéro (jusqu'à une minute)", flush=True)
    try:
        proc = connect.connect(port)
    except Exception as exc:
        print(f"[ATTENTION] Vrai numéro non connecté : {exc}\n            Le reste fonctionne.", flush=True)
        return None
    print(f"[OK] WhatsApp : tunnel ouvert pour le +{os.environ.get('WHATSAPP_NUMBER', '')}. "
          "Si « A FAIRE » est affiché au-dessus, faites d'abord cette étape.", flush=True)
    return proc


def main() -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    n = stop_old_versions()
    if n:
        print(f"[OK] Ancienne version de MaintiDoc arrêtée ({n} programme(s))", flush=True)
    ports = {API: choose_port(8000), VOICE: choose_port(8002), WEB: choose_port(8501)}
    # l'application web garde son moteur intégré ; l'assistante passe par l'API de CE dossier
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "WHATSAPP_PORT": str(ports[VOICE]),
           "WHATSAPP_PUBLIC_URL": f"http://localhost:{ports[VOICE]}",
           "WHATSAPP_INTERNAL_URL": f"http://127.0.0.1:{ports[VOICE]}"}
    env.setdefault("WHATSAPP_PHONE_ACCESS", "true")
    env.setdefault("TELEGRAM_AVEC_ASSISTANTE", "true")
    envs = {API: env, VOICE: {**env, "MAINTIDOC_API_URL": f"http://127.0.0.1:{ports[API]}"}, WEB: env}
    procs: dict[str, subprocess.Popen] = {}
    restarts: dict[str, int] = {}
    extra: list[subprocess.Popen] = []
    todo = services(ports)
    try:
        for name, _, cmd in todo:   # démarrés ensemble : deux fois plus rapide
            print(f"[...] {name} : démarrage", flush=True)
            log_path(name).write_bytes(b"")
            procs[name] = start(name, cmd, envs[name])
        deadline = time.monotonic() + START_S
        for name, path, _ in todo:
            while not healthy(ports[name], path):
                if procs[name].poll() is not None or time.monotonic() > deadline:
                    print(f"[ERREUR] {name} n'a pas démarré. Dernières lignes ({log_path(name)}) :\n{tail(name)}",
                          flush=True)
                    if name == WEB:
                        return 1
                    break
                time.sleep(0.5)
            else:
                print(f"[OK] {name} (port {ports[name]})", flush=True)
        url = f"http://localhost:{ports[WEB]}"
        print(f"\nMaintiDoc est prêt : {url}\nCompte : tech.amine   Mot de passe : Amine-Demo-2026\n"
              "Onglet « Appel & Assistante » pour appeler l'assistante.\n"
              "Laissez cette fenêtre ouverte. Ctrl+C pour tout arrêter.", flush=True)
        if "--sans-navigateur" not in sys.argv:
            webbrowser.open(url)
        show_telegram(ports[VOICE])
        tunnel = connect_whatsapp(ports[VOICE]) if procs[VOICE].poll() is None else None
        if tunnel is not None:
            extra.append(tunnel)
        while True:
            time.sleep(2)
            for name, _, cmd in todo:
                if procs[name].poll() is None or restarts.get(name, 0) > 3:
                    continue
                restarts[name] = restarts.get(name, 0) + 1
                if restarts[name] > 3:
                    print(f"[ERREUR] {name} s'arrête sans cesse. Dernières lignes :\n{tail(name)}", flush=True)
                    if name == WEB:
                        return 1
                    continue
                print(f"[...] {name} s'est arrêté : redémarrage", flush=True)
                procs[name] = start(name, cmd, envs[name])
    except KeyboardInterrupt:
        print("\nArrêt de MaintiDoc…")
        return 0
    finally:
        for p in [*extra, *procs.values()]:
            if p.poll() is None:
                p.terminate()
        for p in procs.values():
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
