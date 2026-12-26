"""Accès à l'assistante depuis un téléphone du même réseau Wi-Fi (WHATSAPP_PHONE_ACCESS=true).

Un navigateur n'autorise le micro qu'en HTTPS : un certificat auto-signé est créé pour l'adresse du PC sur le réseau.
Le téléphone affiche donc un avertissement à accepter une fois. Désactivé par défaut : l'assistante devient visible sur
le réseau local, mais sans session reliée à un compte elle ne donne aucun contenu.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import os
import socket
from pathlib import Path
from typing import Optional

PORT = int(os.environ.get("WHATSAPP_PHONE_PORT", "8443"))
_state: dict[str, int] = {"port": 0}   # 0 : accès téléphone non activé


def lan_ip() -> Optional[str]:
    """Adresse du PC sur le réseau local : interface de la route par défaut (aucun paquet n'est envoyé)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    return None


def url() -> Optional[str]:
    ip = lan_ip() if _state["port"] else None
    return f"https://{ip}:{_state['port']}/assistante" if ip else None


def certificate(folder: Path, ip: str) -> tuple[str, str]:
    """Certificat auto-signé (30 jours) pour cette adresse ; clé conservée dans data/state (hors Git)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = folder / "telephone_cert.pem", folder / "telephone_key.pem"
    now = dt.datetime.now(dt.timezone.utc)
    if cert_path.exists() and key_path.exists():
        with contextlib.suppress(ValueError, x509.ExtensionNotFound):
            old = x509.load_pem_x509_certificate(cert_path.read_bytes())
            names = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if ipaddress.ip_address(ip) in names.get_values_for_type(x509.IPAddress) and \
                    old.not_valid_after_utc > now + dt.timedelta(days=2):
                return str(cert_path), str(key_path)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MaintiDoc")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    with contextlib.suppress(OSError):
        key_path.chmod(0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_path), str(key_path)


def _free(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) != 0


async def serve(app, main_server, enabled: bool) -> None:
    """Sert l'application en local et, si demandé, en HTTPS sur le réseau local (même processus, mêmes sessions)."""
    import uvicorn

    ip = lan_ip() if enabled and os.environ.get("WHATSAPP_PHONE_ACCESS", "false").lower() == "true" else None
    second = None
    if ip:
        port = next((p for p in range(PORT, PORT + 6) if _free(p)), 0)  # une ancienne version peut occuper le port
        if port:
            from maintidoc.config import get_settings

            cert, key = certificate(Path(get_settings().checkpoint_db_path).parent, ip)

            class PhoneServer(uvicorn.Server):
                @contextlib.contextmanager
                def capture_signals(self):  # Ctrl+C est géré par le serveur principal
                    yield

            second = PhoneServer(uvicorn.Config(app, host="0.0.0.0", port=port, ssl_certfile=cert, ssl_keyfile=key,  # nosec B104
                                                lifespan="off", log_level="warning"))
    if second is None:
        await main_server.serve()
        return
    task = asyncio.create_task(second.serve())
    _state["port"] = port
    try:
        await main_server.serve()
    finally:
        _state["port"] = 0
        second.should_exit = True
        await task
