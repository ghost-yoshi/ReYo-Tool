"""Compile le frontend en mode SPA et dépose le résultat dans ./static.

Utilisé par les déploiements qui n'exécutent pas le Dockerfile (Vercel) :
`buildCommand = "python3 build.py"`. `vercel.json` sert ensuite ./static sur "/"
et route /api/* vers app.py (FastAPI).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent
FRONT = RACINE / "frontend"
CANDIDATS_SORTIE = [
    FRONT / ".output" / "public",
    FRONT / ".vercel" / "output" / "static",
    FRONT / "dist" / "client",
    FRONT / "dist",
]
DESTINATION = RACINE / "static"


def _trouver_sortie() -> Path | None:
    return next((chemin for chemin in CANDIDATS_SORTIE if chemin.is_dir()), None)


def main() -> int:
    if shutil.which("npm") is None:
        print("npm introuvable : impossible de compiler le frontend.", file=sys.stderr)
        return 1

    subprocess.run(["npm", "--prefix", str(FRONT), "ci", "--no-audit", "--no-fund"], check=True)
    subprocess.run(
        ["npm", "--prefix", str(FRONT), "run", "build"],
        check=True,
        env={**os.environ, "VITE_REYO_API_URL": "/api"},
    )

    sortie = _trouver_sortie()
    if sortie is None:
        print(f"Build introuvable dans : {', '.join(str(c) for c in CANDIDATS_SORTIE)}", file=sys.stderr)
        return 1

    # Le build SPA peut produire _shell.html ; Vercel et StaticFiles cherchent index.html.
    index, coquille = sortie / "index.html", sortie / "_shell.html"
    if not index.exists() and coquille.exists():
        shutil.copyfile(coquille, index)

    shutil.rmtree(DESTINATION, ignore_errors=True)
    shutil.copytree(sortie, DESTINATION)
    print(f"Frontend prêt dans {DESTINATION} (depuis {sortie})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())