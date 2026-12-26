<#
  MaintiDoc — point d'entrée unique (Windows PowerShell). À lancer depuis la racine du projet.

    LANCER.bat (double-clic) = .\run.ps1 tout : installe ce qui manque la première fois, puis lance tout.

    .\run.ps1 installer        environnement Python + dépendances + secrets (.env, secrets/)
    .\run.ps1 indexer          extraction du manuel + base vectorielle (étiquette 1)
    .\run.ps1 tout             TOUT lancer : API + assistante vocale + application (Ctrl+C pour arrêter)
    .\run.ps1 aide             cette liste
    .\run.ps1 app              application web Streamlit          -> http://localhost:8501
    .\run.ps1 api              API FastAPI                         -> http://localhost:8000/docs
    .\run.ps1 mcp              serveur MCP en HTTP (service séparé) -> http://localhost:8765/mcp
    .\run.ps1 gradio           interface Gradio                    -> http://localhost:7860   (api lancée)
    .\run.ps1 voix             télécharge les modèles de voix (une fois, ~560 Mo)
    .\run.ps1 whatsapp         WhatsApp : webhook + simulateur     -> http://localhost:8002/simulateur   (api lancée)
    .\run.ps1 numero           branche votre vrai numéro WhatsApp (compte Meta), une question après l'autre
    .\run.ps1 telegram         enregistre votre bot Telegram (une fois), puis lance TOUT   (= TELEGRAM.bat)
    .\run.ps1 discord          client Discord   (api lancée)
    .\run.ps1 demo             scénarios de soutenance du sujet (§14) dans le terminal
    .\run.ps1 tests            tous les tests automatiques
    .\run.ps1 verifier         tests étiquette par étiquette + bilan OK / ECHEC
    .\run.ps1 evaluation       150 scénarios + garde-fou de non-régression (étiquette 6)
    .\run.ps1 finetuning       fine-tuning du reranker + rapport (étiquette 6)
    .\run.ps1 docker           plateforme complète avec Docker Compose (étiquette 7)
    .\run.ps1 ollama [modele]  branche le modèle Ollama installé sur ce PC (réponses rédigées)

  Par défaut : mode RAPIDE (TF-IDF + reranker lexical, base locale) -> aucun téléchargement de modèle.
  Ajouter -Modeles pour BGE-M3, CLIP, bge-reranker et Qdrant (paramètres du fichier .env).
  Si PowerShell refuse le script :  Set-ExecutionPolicy -Scope Process Bypass
#>
param(
  [Parameter(Position = 0)]
  [ValidateSet("installer", "indexer", "app", "api", "mcp", "gradio", "voix", "whatsapp", "telegram", "discord", "demo", "tests", "verifier", "evaluation", "finetuning", "docker", "ollama", "numero", "tout", "aide")]
  [string]$Action = "tout",
  [Parameter(Position = 1)]
  [string]$Modele = "",
  [switch]$Modeles
)

$ErrorActionPreference = "Continue"   # un avertissement Python ne doit pas interrompre le script
Set-Location $PSScriptRoot

# --- Environnement commun ---------------------------------------------------
$tesseract = "C:\Program Files\Tesseract-OCR"
if ((Test-Path $tesseract) -and ($env:Path -notlike "*Tesseract-OCR*")) { $env:Path += ";$tesseract" }
if (Test-Path ".venv\Scripts\Activate.ps1") { . .\.venv\Scripts\Activate.ps1 }
if (-not $Modeles) {
  $env:MAINTIDOC_EMBEDDING_MODE = "offline"
  $env:MAINTIDOC_VECTOR_BACKEND = "local"
  $env:MAINTIDOC_RERANKER_MODE = "lexical"
}
$env:PYTHONWARNINGS = "ignore"

function Invoke-Etape([string]$Titre, [string[]]$Fichiers) {
  Write-Host "`n=== $Titre ===" -ForegroundColor Cyan
  $sortie = python -m pytest @Fichiers -q -p no:warnings 2>&1
  $ok = ($LASTEXITCODE -eq 0)
  $derniere = ($sortie | Select-Object -Last 1)
  Write-Host $derniere
  if (-not $ok) { $sortie | Select-String "FAILED" | ForEach-Object { Write-Host "   $_" -ForegroundColor Red } }
  return [pscustomobject]@{ Etape = $Titre; Resultat = $(if ($ok) { "OK" } else { "ECHEC" }); Detail = $derniere }
}

function Stop-SiEchec([string]$Etape) {
  if ($LASTEXITCODE -ne 0) {
    Write-Host "`nECHEC : $Etape. Envoyez une capture de ce qui est affiché ci-dessus." -ForegroundColor Red
    exit 1
  }
}

switch ($Action) {
  "installer" {
    if (-not (Test-Path ".venv")) { python -m venv .venv }
    . .\.venv\Scripts\Activate.ps1
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt -r requirements-bots.txt -c constraints.txt   # versions testées
    if ($LASTEXITCODE -ne 0) { python -m pip install -r requirements.txt -r requirements-bots.txt }
    python scripts/setup_env.py
    if (-not (Test-Path "$tesseract\tesseract.exe")) {
      Write-Host "Tesseract (OCR) absent : winget install UB-Mannheim.TesseractOCR" -ForegroundColor Yellow
    }
  }
  "indexer" {
    python scripts/index.py
    python scripts/index.py --with-test-corpus      # index SÉPARÉ des tests et de l'évaluation
  }
  "app" { python -m streamlit run app/streamlit_app.py }
  "ollama" { if ($Modele) { python scripts/configure_ollama.py $Modele } else { python scripts/configure_ollama.py } }
  { $_ -in "tout", "telegram" } {
    # Première fois : installe ce qui manque. Ensuite : lance directement.
    $python = ".\.venv\Scripts\python.exe"
    if (Test-Path $python) { 
      & $python -c "import sys, importlib.util as u; sys.exit(any(u.find_spec(m) is None for m in ('streamlit', 'uvicorn', 'aiortc', 'sherpa_onnx', 'langgraph', 'psutil')))"
    }
    if (-not (Test-Path $python) -or ($LASTEXITCODE -ne 0)) {
      Write-Host "[1/4] Installation (une seule fois, plusieurs minutes)..." -ForegroundColor Cyan
      if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Write-Host "Python absent : winget install Python.Python.3.12, puis relancez." -ForegroundColor Red; exit 1
      }
      if (-not (Test-Path $python)) { python -m venv .venv; Stop-SiEchec "création de l'environnement Python" }
      & $python -m pip install --no-warn-script-location --disable-pip-version-check -r requirements.txt -r requirements-bots.txt -c constraints.txt
      Stop-SiEchec "installation des bibliothèques"
    }
    if (-not (Test-Path ".env") -or -not (Test-Path "secrets")) { & $python scripts/setup_env.py; Stop-SiEchec "configuration" }
    if (-not (Test-Path "data\store\local\maintidoc_text\vectors.npy")) {
      Write-Host "[2/4] Lecture du manuel..." -ForegroundColor Cyan
      & $python scripts/index.py; Stop-SiEchec "lecture du manuel"
    }
    if (-not (Test-Path "data\eval_index\store\registry.sqlite")) { & $python scripts/index.py --with-test-corpus }
    & $python scripts/setup_voice.py --si-absent     # un échec ici n'empêche pas l'application de démarrer
    if (-not (Test-Path "$tesseract\tesseract.exe")) {
      Write-Host "Lecture des photos indisponible : winget install UB-Mannheim.TesseractOCR" -ForegroundColor Yellow
    }
    if ($Action -eq "telegram") { & $python -m frontends.telegram_bot --configurer; if ($LASTEXITCODE -ne 0) { exit 1 } }
    & $python scripts/lancer.py
  }
  "api" { python -m uvicorn maintidoc.api.main:app --port 8000 }
  "mcp" { python -m maintidoc.mcp_server.server --http }
  "gradio" { python -m frontends.gradio_app }
  "voix" { python scripts/setup_voice.py }
  "whatsapp" { python -m frontends.whatsapp.server }
  "numero" { python -m frontends.whatsapp.connect }
  "discord" { python -m frontends.discord_bot }
  "demo" {
    $env:MAINTIDOC_MCP_TRANSPORT = "local"
    python scripts/demo.py --avec-corpus-test
  }
  "tests" { python -m pytest -q -p no:warnings }
  "verifier" {
    $env:MAINTIDOC_MCP_TRANSPORT = "local"
    $bilan = @(
      (Invoke-Etape "Etat actuel + Etiquette 1 (stockage vectoriel)" @("tests/test_ingestion.py", "tests/test_step1_stores.py")),
      (Invoke-Etape "Etiquette 2 (recherche)" @("tests/test_step2_retrieval.py")),
      (Invoke-Etape "Etiquette 3 (agent LangGraph)" @("tests/test_step3_agent.py")),
      (Invoke-Etape "Etiquette 4 (MCP)" @("tests/test_step4_mcp.py")),
      (Invoke-Etape "Etiquette 5 (securite)" @("tests/test_step5_security.py")),
      (Invoke-Etape "Etiquette 6 (evaluation, fine-tuning)" @("tests/test_step6_evaluation.py")),
      (Invoke-Etape "Etiquette 7 (API, deploiement) + conformite" @("tests/test_step7_backend.py", "tests/test_api.py", "tests/test_import_pdf.py", "tests/test_demo_etiquettes.py", "tests/test_whatsapp.py", "tests/test_telegram.py", "tests/test_conformite_sujet.py"))
    )
    Write-Host "`n================ BILAN ================" -ForegroundColor Yellow
    $bilan | Format-Table -AutoSize
    Write-Host "Tests 'skipped' normaux : PGVector (Docker non lancé) et repli fichier de MLflow (MLflow installé)."
  }
  "evaluation" {
    $env:MAINTIDOC_MCP_TRANSPORT = "local"
    $env:OLLAMA_URL = "http://127.0.0.1:9"          # modèle volontairement indisponible : mesure reproductible
    python scripts/run_evaluation.py
    $evalOk = ($LASTEXITCODE -eq 0)
    python scripts/check_regression.py
    if ($evalOk -and ($LASTEXITCODE -eq 0)) { Write-Host "Evaluation OK -> docs/rapports/RAPPORT_EVALUATION.md" -ForegroundColor Green }
    else { Write-Host "Evaluation en ECHEC" -ForegroundColor Red }
  }
  "finetuning" {
    python scripts/finetune_reranker.py
    $env:MAINTIDOC_MCP_TRANSPORT = "local"; $env:OLLAMA_URL = "http://127.0.0.1:9"
    python scripts/run_evaluation.py --reranker lexical --out data/eval/report_lexical.json
    python scripts/run_evaluation.py --reranker adapted --out data/eval/report_adapted.json
    python scripts/make_finetuning_report.py
  }
  "docker" {
    if (-not (Test-Path "secrets")) { python scripts/setup_env.py }
    docker compose up -d --build
    Write-Host "Web : http://localhost:8501   API : http://localhost:8000/docs   MLflow : http://localhost:5000"
    Write-Host "Puis : docker compose exec ollama ollama pull qwen3.8:27b ; docker compose exec api python scripts/index.py --backend pgvector"
  }
  default { Get-Content $PSCommandPath -TotalCount 29 | Select-Object -Skip 1 }
}
