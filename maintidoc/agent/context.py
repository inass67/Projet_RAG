"""Identité de la requête en cours (variable de contexte), sans la stocker dans l'état du graphe."""
from contextvars import ContextVar

CURRENT_IDENTITY: ContextVar[str] = ContextVar("maintidoc_identity", default="")
