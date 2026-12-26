#!/usr/bin/env bash
# Retour à la version précédente en cas de régression (sujet §11.8).
#   ./scripts/rollback.sh 1.0.0
# Les images sont étiquetées par version (maintidoc:<version>) ; données, index et tickets sont dans des volumes
# persistants et ne sont pas touchés. Prompts et reranker se rétablissent aussi par configuration :
#   MAINTIDOC_PROMPT_VERSION=answer_v1   MAINTIDOC_RERANKER_MODE=auto
set -euo pipefail
VERSION="${1:?usage : rollback.sh <version précédente>}"
docker image inspect "maintidoc:${VERSION}" >/dev/null || { echo "Image maintidoc:${VERSION} absente"; exit 1; }
MAINTIDOC_VERSION="${VERSION}" docker compose up -d --no-build mcp api ui
sleep 5
curl -fs http://localhost:8000/health && echo -e "\nRetour arrière vers ${VERSION} effectué."
