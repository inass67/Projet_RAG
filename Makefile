# MaintiDoc — point d'entrée unique (macOS / Linux). Équivalent de run.ps1 (Windows).
#   make installer | indexer | tout | app | api | mcp | gradio | voix | whatsapp | telegram | discord |
#        ollama | demo | tests | verifier | evaluation | finetuning | docker
# Mode RAPIDE par défaut (sans téléchargement de modèles) ; avec les modèles : make app MODELES=1
# utilise automatiquement .venv s'il existe (créé par « make installer »)
PY ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
ifndef MODELES
export MAINTIDOC_EMBEDDING_MODE = offline
export MAINTIDOC_VECTOR_BACKEND = local
export MAINTIDOC_RERANKER_MODE = lexical
endif
export PYTHONWARNINGS = ignore

.PHONY: numero tout installer indexer app api mcp gradio voix whatsapp telegram discord ollama verifier demo tests evaluation finetuning docker

installer:
	python3 -m venv .venv
	.venv/bin/python -m pip install --upgrade pip
	.venv/bin/python -m pip install -r requirements.txt -r requirements-bots.txt -c constraints.txt \
	  || .venv/bin/python -m pip install -r requirements.txt -r requirements-bots.txt
	.venv/bin/python scripts/setup_env.py
	@command -v tesseract >/dev/null || echo "Tesseract (OCR) absent : brew install tesseract tesseract-lang"

indexer:
	$(PY) scripts/index.py && $(PY) scripts/index.py --with-test-corpus

# API + assistante vocale + application, dans un seul terminal (Ctrl+C pour arrêter)
tout:
	@test -x .venv/bin/python || $(MAKE) installer
	@test -f .env || .venv/bin/python scripts/setup_env.py
	@test -f data/store/local/maintidoc_text/vectors.npy || .venv/bin/python scripts/index.py
	@test -f data/eval_index/store/registry.sqlite || .venv/bin/python scripts/index.py --with-test-corpus
	-@.venv/bin/python scripts/setup_voice.py --si-absent
	.venv/bin/python scripts/lancer.py

app:
	$(PY) -m streamlit run app/streamlit_app.py

api:
	$(PY) -m uvicorn maintidoc.api.main:app --port 8000

mcp:
	$(PY) -m maintidoc.mcp_server.server --http

# --- Autres interfaces : lancer d'abord « make api » dans un autre terminal ---
gradio:
	$(PY) -m frontends.gradio_app

voix:
	$(PY) scripts/setup_voice.py

whatsapp:
	$(PY) -m frontends.whatsapp.server

numero:
	$(PY) -m frontends.whatsapp.connect

telegram:
	@test -x .venv/bin/python || $(MAKE) installer
	$(PY) -m frontends.telegram_bot --configurer
	$(MAKE) tout

discord:
	$(PY) -m frontends.discord_bot

ollama:
	$(PY) scripts/configure_ollama.py $(MODELE)

demo:
	MAINTIDOC_MCP_TRANSPORT=local $(PY) scripts/demo.py --avec-corpus-test

tests:
	$(PY) -m pytest -q -p no:warnings

# tests étiquette par étiquette (chaque ligne : une étiquette)
verifier:
	@for e in "Etat_actuel+1:test_ingestion test_step1_stores" "2:test_step2_retrieval" "3:test_step3_agent" \
	  "4:test_step4_mcp" "5:test_step5_security" "6:test_step6_evaluation" \
	  "7:test_step7_backend test_api test_import_pdf test_demo_etiquettes test_whatsapp test_telegram test_conformite_sujet"; do \
	  nom=$${e%%:*}; fichiers=$$(for f in $${e#*:}; do printf 'tests/%s.py ' $$f; done); \
	  res=$$($(PY) -m pytest $$fichiers -q -p no:warnings 2>&1) && etat=OK || etat=ECHEC; \
	  printf 'Etiquette %-14s %-6s %s\n' "$$nom" "$$etat" "$$(echo "$$res" | tail -1)"; \
	done

evaluation:
	MAINTIDOC_MCP_TRANSPORT=local OLLAMA_URL=http://127.0.0.1:9 $(PY) scripts/run_evaluation.py && $(PY) scripts/check_regression.py

finetuning:
	$(PY) scripts/finetune_reranker.py
	MAINTIDOC_MCP_TRANSPORT=local OLLAMA_URL=http://127.0.0.1:9 $(PY) scripts/run_evaluation.py --reranker lexical --out data/eval/report_lexical.json
	MAINTIDOC_MCP_TRANSPORT=local OLLAMA_URL=http://127.0.0.1:9 $(PY) scripts/run_evaluation.py --reranker adapted --out data/eval/report_adapted.json
	$(PY) scripts/make_finetuning_report.py

docker:
	test -d secrets || $(PY) scripts/setup_env.py
	docker compose up -d --build
