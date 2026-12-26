"""Branche le vrai numéro WhatsApp (Meta) sur ce PC, sans modifier de fichier à la main.

    .\\run.ps1 numero      ou      make numero

  1. demande le jeton, le secret et l'identifiant du numéro (saisie masquée, enregistrés seulement dans .env) ;
  2. vérifie chaque valeur auprès de Meta, active les appels et enregistre le numéro public ;
  3. au lancement suivant, « LANCER.bat » ouvre un tunnel HTTPS (cloudflared) et déclare le webhook à Meta.

Le tunnel ne donne accès qu'à /webhook (signature de Meta obligatoire) : voir server.py.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import requests

from frontends.whatsapp.cloud_api import CloudApi, WhatsAppError, read_env

ROOT = Path(__file__).resolve().parent.parent.parent
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CLOUDFLARED = [r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe"]


def save_env(values: dict[str, str], path: Path = ROOT / ".env") -> None:
    """Remplace ou ajoute des lignes NOM=valeur dans .env, sans toucher au reste."""
    lines, left = path.read_text(encoding="utf-8").splitlines() if path.exists() else [], dict(values)
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        out.append(f"{key}={left.pop(key)}" if key in left else line)
    out += [f"{k}={v}" for k, v in left.items()]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


class Meta:
    """Appels d'administration à l'API Graph (configuration seulement)."""

    def __init__(self, token: str, app_secret: str, api: Optional[CloudApi] = None) -> None:
        self.token, self.app_secret = token, app_secret
        self.api = api or CloudApi(token, "")

    def _call(self, method: str, path: str, token: str, **data) -> dict:
        r = requests.request(method, f"{self.api.root}/{path}", headers={"Authorization": f"Bearer {token}"},
                             **({"params": data} if method == "GET" else {"data": data}), timeout=20)
        return self.api._check(r)

    def token_info(self) -> dict:
        """Application, date d'expiration et comptes WhatsApp accessibles avec ce jeton."""
        d = self._call("GET", "debug_token", self.token, input_token=self.token).get("data", {})
        accounts = [i for s in d.get("granular_scopes", []) if s.get("scope", "").startswith("whatsapp_business")
                    for i in s.get("target_ids", [])]
        return {"app_id": str(d.get("app_id", "")), "expires_at": int(d.get("expires_at") or 0),
                "accounts": list(dict.fromkeys(accounts))}

    def check_secret(self, app_id: str) -> None:
        """Le secret est faux si Meta refuse la preuve calculée avec lui."""
        self._call("GET", app_id, f"{app_id}|{self.app_secret}", fields="id")

    def numbers(self, account: str) -> list[dict]:
        proof = hmac.new(self.app_secret.encode(), self.token.encode(), hashlib.sha256).hexdigest()
        return self._call("GET", f"{account}/phone_numbers", self.token, appsecret_proof=proof,
                          fields="id,display_phone_number,verified_name").get("data", [])

    def subscribe_fields(self, app_id: str, url: str, verify_token: str) -> None:
        """Abonne l'application aux champs « messages » et « calls » (équivalent du bouton de la page Configuration)."""
        self._call("POST", f"{app_id}/subscriptions", f"{app_id}|{self.app_secret}", object="whatsapp_business_account",
                   callback_url=f"{url}/webhook", verify_token=verify_token, fields="messages,calls")

    def subscribe_app(self, account: str) -> None:
        """Abonne l'application au compte : Meta l'exige avant d'accepter une adresse propre au compte."""
        self._call("POST", f"{account}/subscribed_apps", self.token)

    def set_address(self, account: str, url: str, verify_token: str) -> None:
        """Dirige les événements du compte vers l'adresse du jour (le tunnel en change à chaque lancement)."""
        self._call("POST", f"{account}/subscribed_apps", self.token, override_callback_uri=f"{url}/webhook",
                   verify_token=verify_token)


def explain(exc: Exception) -> str:
    text = str(exc)
    if " 190 " in text:
        return "jeton invalide ou expiré : cliquez de nouveau sur « Generate access token » (API Setup)"
    return text


# --------------------------------------------------------------------------- #
# Première configuration
# --------------------------------------------------------------------------- #
def configure(ask: Callable[[str], str] = input, ask_secret: Callable[[str], str] = getpass.getpass,
              env_path: Path = ROOT / ".env") -> int:
    print("Numéro WhatsApp de l'assistante. Rien n'est affiché quand vous collez un secret : c'est normal.\n"
          "Ne montrez ces valeurs à personne. Elles restent dans le fichier .env de ce PC.\n")
    token = ask_secret("1/2 Jeton (Meta > WhatsApp > API Setup > Generate access token) : ").strip()
    secret = ask_secret("2/2 Secret (Meta > App settings > Basic > App secret > Show) : ").strip()
    if not token or not secret:
        print("[ERREUR] Une valeur est vide. Relancez la commande.")
        return 1
    meta = Meta(token, secret)
    try:
        info = meta.token_info()
        print("[OK] Jeton accepté par Meta")
        meta.check_secret(info["app_id"])
        print("[OK] Secret accepté par Meta")
        accounts = info["accounts"] or [ask("Identifiant du compte (API Setup > WhatsApp Business Account ID) : ").strip()]
        found = [(a, n) for a in accounts for n in meta.numbers(a)]
    except (WhatsAppError, requests.RequestException) as exc:
        print(f"[ERREUR] {explain(exc)}")
        return 1
    if not found:
        print("[ERREUR] Aucun numéro sur ce compte : ouvrez API Setup dans Meta et choisissez un numéro dans « From ».")
        return 1
    for i, (_, n) in enumerate(found, 1):
        print(f"  {i}. {n.get('display_phone_number')}  {n.get('verified_name', '')}")
    choice = ask(f"Quel numéro (1 à {len(found)}) ? ").strip() if len(found) > 1 else "1"
    if not choice.isdigit() or not 1 <= int(choice) <= len(found):
        print("[ERREUR] Choix invalide. Relancez la commande.")
        return 1
    account, number = found[int(choice) - 1]
    public = re.sub(r"\D", "", number.get("display_phone_number", ""))
    save_env({"WHATSAPP_TOKEN": token, "WHATSAPP_APP_SECRET": secret, "WHATSAPP_PHONE_NUMBER_ID": number["id"],
              "WHATSAPP_NUMBER": public, "WHATSAPP_APP_ID": info["app_id"], "WHATSAPP_ACCOUNT_ID": account,
              "WHATSAPP_VERIFY_TOKEN": read_env("WHATSAPP_VERIFY_TOKEN") or secrets.token_urlsafe(24)}, env_path)
    print(f"[OK] Numéro de l'assistante enregistré : +{public}")
    if info["expires_at"]:
        print(f"     Jeton valable jusqu'au {time.strftime('%d/%m/%Y à %H:%M', time.localtime(info['expires_at']))}. "
              "Ensuite, refaites cette commande.")
    try:
        CloudApi(token, number["id"]).enable_calling()
        print("[OK] Appels activés par Meta sur ce numéro")
    except (WhatsAppError, requests.RequestException) as exc:
        print(f"[ATTENTION] Meta refuse d'activer les appels : {explain(exc)}\n"
              "     Les messages écrits et vocaux peuvent marcher quand même. Cause fréquente : ligne de crédit absente.")
    if not find_cloudflared():
        print("[A FAIRE] Installez le tunnel : winget install Cloudflare.cloudflared   puis rouvrez le terminal.")
    print("\nLancez maintenant .\\LANCER.bat (ou make tout).")
    return 0


# --------------------------------------------------------------------------- #
# À chaque lancement : tunnel + webhook
# --------------------------------------------------------------------------- #
def configured() -> bool:
    return all(read_env(n) for n in ("WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_PHONE_NUMBER_ID",
                                     "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_ID", "WHATSAPP_ACCOUNT_ID"))


def find_cloudflared() -> Optional[str]:
    return shutil.which("cloudflared") or next((p for p in CLOUDFLARED if os.path.exists(p)), None)


def open_tunnel(port: int, timeout: float = 40) -> tuple[subprocess.Popen, str]:
    """Tunnel HTTPS temporaire (sans compte). L'adresse change à chaque lancement."""
    exe = find_cloudflared()
    if not exe:
        raise RuntimeError("cloudflared absent : winget install Cloudflare.cloudflared, puis rouvrez le terminal")
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    found: list[str] = []
    ready = threading.Event()

    def read() -> None:  # lit en continu : un tampon plein bloquerait le tunnel
        for line in proc.stdout:
            m = TUNNEL_RE.search(line)
            if m and not found:
                found.append(m[0])
            if "Registered tunnel connection" in line:
                ready.set()
        ready.set()

    threading.Thread(target=read, daemon=True).start()
    ready.wait(timeout)
    if not found or proc.poll() is not None:
        proc.kill()
        raise RuntimeError("le tunnel ne s'ouvre pas : connexion Internet ou pare-feu")
    return proc, found[0]


def _retry(action: Callable[[], None], attempts: int, pause: float) -> Optional[str]:
    """Meta appelle l'adresse aussitôt, et un tunnel neuf met parfois du temps à répondre. Renvoie l'erreur finale."""
    for i in range(attempts):
        try:
            action()
            return None
        except (WhatsAppError, requests.RequestException) as exc:
            error = exc
            if " 190 " in str(exc):  # jeton ou secret refusé : inutile d'insister
                break
            if i < attempts - 1:
                time.sleep(pause)
    return explain(error)


def connect(port: int, attempts: int = 5, pause: float = 4) -> subprocess.Popen:
    """Ouvre le tunnel et déclare son adresse à Meta. Affiche ce qui reste à faire à la main, si besoin."""
    proc, url = open_tunnel(port)
    meta, verify = Meta(read_env("WHATSAPP_TOKEN"), read_env("WHATSAPP_APP_SECRET")), read_env("WHATSAPP_VERIFY_TOKEN")
    account, app = read_env("WHATSAPP_ACCOUNT_ID"), read_env("WHATSAPP_APP_ID")
    failed = _retry(lambda: meta.subscribe_app(account), 2, pause)
    if failed and "jeton invalide" in failed:
        proc.kill()
        raise RuntimeError(failed)
    failed = _retry(lambda: meta.set_address(account, url, verify), attempts, pause)
    if _retry(lambda: meta.subscribe_fields(app, url, verify), 2, pause):
        # Sans adresse propre au compte, Meta garde celle de sa page, qui change avec le tunnel.
        when = "à chaque lancement" if failed else "une seule fois"
        print((f"[ATTENTION] Meta refuse l'adresse automatique : {failed}\n" if failed else "")
              + f"[A FAIRE {when}] Dans Meta : WhatsApp > Configuration > Webhook\n"
              f"     Callback URL : {url}/webhook\n     Verify token : {verify}\n"
              "     Cliquez sur « Verify and save », puis abonnez-vous à « messages » et « calls ».", flush=True)
    return proc


if __name__ == "__main__":
    from maintidoc.config import get_settings

    get_settings()  # charge .env
    sys.exit(configure())
