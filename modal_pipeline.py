"""Modal scheduled pipeline for NWSL Prediction Model & GitHub Pages updates.

Replaces the GitHub Actions cron schedule with Modal's timezone-aware scheduler
(9:00 AM and 5:00 PM America/Los_Angeles daily, automatically handling PST/PDT).
Every run clones the latest commit from GitHub, runs ``scripts/run_update.sh``
(optional Google Drive sync, transaction scraper, R model + Monte Carlo sims,
JSON/logo export), and pushes updated artifacts back to ``main`` so GitHub Pages
rebuilds automatically.

Setup:
    pip install modal
    modal setup
    modal secret create --force nwsl-predictions \\
      GITHUB_TOKEN=github_pat_... \\
      MOVES_XLSX_URL="https://docs.google.com/spreadsheets/d/.../export?format=xlsx" \\
      DEPTH_CHART_URL="https://docs.google.com/spreadsheets/d/.../export?format=xlsx" \\
      GOOGLE_SERVICE_ACCOUNT_JSON="$(cat service-account.json)"

Test & Deploy:
    modal run modal_pipeline.py --dry-run
    modal run modal_pipeline.py
    modal deploy modal_pipeline.py
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import modal

APP_NAME = "nwsl-predictions"
REPO_URL = "https://github.com/tlarner1/nwsl-predictions.git"
DEFAULT_BRANCH = "main"
DEFAULT_SEASON = "2027"
SECRET_NAME = "nwsl-predictions"

R_PACKAGES = [
    "tidyverse",
    "httr2",
    "jsonlite",
    "openxlsx",
    "readxl",
    "rvest",
    "xml2",
    "gt",
    "gtExtras",
    "ggrepel",
    "scales",
]

_r_pkgs_literal = ", ".join(f'"{pkg}"' for pkg in R_PACKAGES)
_r_install_expr = (
    "os_release <- readLines('/etc/os-release'); "
    "codename_line <- grep('^VERSION_CODENAME=', os_release, value = TRUE); "
    "codename <- if (length(codename_line) > 0) "
    "sub('^VERSION_CODENAME=', '', gsub('\"', '', codename_line[1])) else ''; "
    "if (!nzchar(codename)) stop('Could not determine VERSION_CODENAME from /etc/os-release'); "
    "options(HTTPUserAgent = sprintf('R/%s R (%s)', getRversion(), "
    "paste(getRversion(), R.version['platform'], R.version['arch'], R.version['os']))); "
    "repo <- sprintf('https://packagemanager.posit.co/cran/__linux__/%s/latest', codename); "
    f"pkgs <- c({_r_pkgs_literal}); "
    "missing <- pkgs[!(pkgs %in% rownames(installed.packages()))]; "
    "if (length(missing) > 0) install.packages(missing, repos = repo, Ncpus = 2L); "
    "for (p in pkgs) { "
    "if (!requireNamespace(p, quietly = TRUE)) stop(paste('Package failed to install:', p)); "
    "suppressPackageStartupMessages(library(p, character.only = TRUE)) "
    "}"
)

image = (
    modal.Image.from_registry("rocker/r-ver:4.4.1", add_python="3.12")
    .entrypoint([])
    .apt_install(
        "git",
        "curl",
        "ca-certificates",
        "libcurl4-openssl-dev",
        "libssl-dev",
        "libxml2-dev",
        "libfontconfig1-dev",
        "libharfbuzz-dev",
        "libfribidi-dev",
        "libfreetype6-dev",
        "libpng-dev",
        "libtiff5-dev",
        "libjpeg-dev",
        "libicu-dev",
        "zlib1g-dev",
        "libnode-dev",
    )
    .pip_install("openpyxl", "beautifulsoup4", "google-auth", "requests")
    .run_commands(f"DOWNLOAD_STATIC_LIBV8=1 Rscript -e {shlex.quote(_r_install_expr)}")
)

app = modal.App(APP_NAME)


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET_NAME, required_keys=["GITHUB_TOKEN"])],
    schedule=modal.Cron("0 9,17 * * *", timezone="America/Los_Angeles"),
    timeout=900,
    retries=modal.Retries(
        max_retries=2,
        initial_delay=30.0,
        backoff_coefficient=2.0,
    ),
    cpu=2.0,
    memory=2048,
)
def refresh_nwsl_model(
    season: str = DEFAULT_SEASON,
    branch: str = DEFAULT_BRANCH,
    dry_run: bool = False,
) -> None:
    """Clone latest repo state, run the NWSL update pipeline, and push changes."""
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not dry_run and not github_token:
        raise RuntimeError(
            f"GITHUB_TOKEN in Modal secret '{SECRET_NAME}' is empty; "
            "cannot push updates unless dry_run=True."
        )

    with tempfile.TemporaryDirectory(prefix="nwsl-predictions-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        repo_dir = tmp_path / "repo"

        env = os.environ.copy()
        env["PYTHON_BIN"] = sys.executable
        env["GIT_BRANCH"] = branch
        env["GIT_TERMINAL_PROMPT"] = "0"

        if github_token:
            askpass_path = tmp_path / "git-askpass.sh"
            askpass_path.write_text(
                "#!/usr/bin/env sh\n"
                'case "${1:-}" in\n'
                '  [Uu]sername*) printf "%s\\n" "x-access-token" ;;\n'
                '  *) printf "%s\\n" "${GITHUB_TOKEN:-}" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            askpass_path.chmod(0o700)
            env["GIT_ASKPASS"] = str(askpass_path)

        subprocess.run(
            [
                "git",
                "clone",
                "--depth=1",
                "--branch",
                branch,
                REPO_URL,
                str(repo_dir),
            ],
            env=env,
            check=True,
        )

        cmd = ["bash", "scripts/run_update.sh", f"--season={season}"]
        if not dry_run:
            cmd.append("--push")

        subprocess.run(cmd, cwd=repo_dir, env=env, check=True)


@app.local_entrypoint()
def main(
    season: str = DEFAULT_SEASON,
    branch: str = DEFAULT_BRANCH,
    dry_run: bool = False,
) -> None:
    """Run the NWSL update pipeline once on Modal."""
    refresh_nwsl_model.remote(season=season, branch=branch, dry_run=dry_run)
