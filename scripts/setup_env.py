"""Prépare l'environnement local et Docker (Étapes 5 et 7) — secrets générés, jamais commités.

Usage :  python scripts/setup_env.py            (idempotent : ne remplace pas un secret existant)
         python scripts/setup_env.py --rotate   (rotation : nouveaux secrets ; l'ancien secret d'identité
                                                 est conservé dans MAINTIDOC_IDENTITY_SECRET_PREVIOUS)
Crée :
  .env                     configuration locale (copie de .env.example + secrets)
  secrets/identity_secret  secrets/approval_secret  secrets/metrics_token  secrets/grafana_admin_password
  secrets/telegram_bot_token  secrets/discord_bot_token   (vides : à remplir si les bots sont utilisés)
  secrets/whatsapp_token  secrets/whatsapp_app_secret  secrets/whatsapp_verify_token   (vides, idem)
.env et secrets/ sont dans .gitignore ; la CI vérifie qu'aucun secret n'est commité (gitleaks).
"""
from __future__ import annotations

import os
import secrets
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets"
GENERATED = ("identity_secret", "approval_secret", "metrics_token", "grafana_admin_password")
EMPTY = ("telegram_bot_token", "discord_bot_token", "whatsapp_token", "whatsapp_app_secret", "whatsapp_verify_token")


def _write_secret(name: str, value: str, overwrite: bool) -> bool:
    path = SECRETS / name
    if path.exists() and not overwrite:
        return False
    path.write_text(value, encoding="utf-8")
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)  # lisible par le conteneur
    except OSError:
        pass
    return True


def main() -> None:
    rotate = "--rotate" in sys.argv
    SECRETS.mkdir(exist_ok=True)
    previous = (SECRETS / "identity_secret").read_text().strip() if (SECRETS / "identity_secret").exists() else ""
    made = [n for n in GENERATED if _write_secret(n, secrets.token_urlsafe(32), overwrite=rotate)]
    made += [n for n in EMPTY if _write_secret(n, "", overwrite=False)]

    env, example = ROOT / ".env", ROOT / ".env.example"
    lines = (env if env.exists() else example).read_text(encoding="utf-8").splitlines()
    values = {"MAINTIDOC_IDENTITY_SECRET": (SECRETS / "identity_secret").read_text().strip(),
              "MAINTIDOC_APPROVAL_SECRET": (SECRETS / "approval_secret").read_text().strip(),
              "MAINTIDOC_METRICS_TOKEN": (SECRETS / "metrics_token").read_text().strip()}
    if rotate and previous:
        values["MAINTIDOC_IDENTITY_SECRET_PREVIOUS"] = previous
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values and (rotate or line.strip() == f"{key}="):
            line = f"{key}={values[key]}"
            done.add(key)
        elif key in values:
            done.add(key)
        out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in done]
    env.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f".env prêt. Secrets {'renouvelés' if rotate else 'créés'} : {made or 'déjà présents'}")
    print("Bots : renseignez secrets/telegram_bot_token et/ou secrets/discord_bot_token si besoin (WhatsApp : docs/WHATSAPP.md).")


if __name__ == "__main__":
    main()
