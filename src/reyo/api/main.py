import json
import logging
import os
import re
import time
import unicodedata
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from reyo.prompts import PROMPT_STRUCTURE, PROMPT_STRUCTURE_VERSION, construire_prompt_reparation
from reyo.render.renderer_docx import DocxRenderer
from reyo.render.theme import THEMES_PREDEFINIS, ThemeConfig
from reyo.schema import Structure
from reyo.validation import valider_structure

logger = logging.getLogger(__name__)

MAX_CORPS_OCTETS = 2 * 1024 * 1024  # 2 Mio
RATE_LIMIT_FENETRE_SEC = 60
RATE_LIMIT_RENDER_MAX = int(os.getenv("REYO_RATE_LIMIT_RENDER", "20"))
RATE_LIMIT_API_MAX = int(os.getenv("REYO_RATE_LIMIT_API", "60"))


async def _reponse_json_erreur(send, status: int, detail: str, extra_headers: list[tuple[bytes, bytes]] | None = None) -> None:
    corps = json.dumps({"detail": detail}).encode()
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(corps)).encode()),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": corps})


class LimiteurDebit:
    """Rate limiter en mémoire par IP (fenêtre glissante) pour protéger l'API sur Vercel."""

    def __init__(
        self,
        app,
        *,
        fenetre_sec: int = RATE_LIMIT_FENETRE_SEC,
        limite_api: int = RATE_LIMIT_API_MAX,
        limite_render: int = RATE_LIMIT_RENDER_MAX,
    ) -> None:
        self.app = app
        self.fenetre_sec = fenetre_sec
        self.limite_api = limite_api
        self.limite_render = limite_render
        self._historique: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = Lock()

    @staticmethod
    def _extraire_ip(scope) -> str:
        headers = dict(scope.get("headers") or [])
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1").strip()
        if forwarded:
            return forwarded.split(",")[0].strip()
        real_ip = headers.get(b"x-real-ip", b"").decode("latin-1").strip()
        if real_ip:
            return real_ip
        client = scope.get("client")
        return client[0] if client else "inconnu"

    def _verifier(self, ip: str, groupe: str, limite: int) -> tuple[bool, int, int]:
        maintenant = time.monotonic()
        seuil = maintenant - self.fenetre_sec
        cle = (ip, groupe)
        with self._lock:
            file = self._historique[cle]
            while file and file[0] <= seuil:
                file.popleft()
            if len(file) >= limite:
                attente = max(1, int(self.fenetre_sec - (maintenant - file[0])) + 1)
                return False, 0, attente
            file.append(maintenant)
            restant = max(0, limite - len(file))
            return True, restant, self.fenetre_sec

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or os.getenv("REYO_RATE_LIMIT_ENABLED", "true").lower() == "false":
            await self.app(scope, receive, send)
            return

        chemin = scope.get("path", "")
        if not chemin.startswith("/api/") or chemin == "/api/health":
            await self.app(scope, receive, send)
            return

        est_render = chemin == "/api/render"
        groupe = "render" if est_render else "api"
        limite = self.limite_render if est_render else self.limite_api
        ip = self._extraire_ip(scope)

        autorise, restant, reset_sec = self._verifier(ip, groupe, limite)
        if not autorise:
            await _reponse_json_erreur(
                send,
                429,
                f"Trop de requêtes. Réessayez dans {reset_sec} s.",
                extra_headers=[
                    (b"retry-after", str(reset_sec).encode()),
                    (b"x-ratelimit-limit", str(limite).encode()),
                    (b"x-ratelimit-remaining", b"0"),
                    (b"x-ratelimit-reset", str(reset_sec).encode()),
                ],
            )
            return

        async def send_avec_entetes(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.extend([
                    (b"x-ratelimit-limit", str(limite).encode()),
                    (b"x-ratelimit-remaining", str(restant).encode()),
                    (b"x-ratelimit-reset", str(reset_sec).encode()),
                ])
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_avec_entetes)


class LimiteurTailleCorps:
    """Refuse en 413 les corps de requête au-delà de `max_octets`."""

    def __init__(self, app, max_octets: int = MAX_CORPS_OCTETS) -> None:
        self.app = app
        self.max_octets = max_octets

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        annonce = dict(scope.get("headers") or []).get(b"content-length")
        if annonce and annonce.isdigit() and int(annonce) > self.max_octets:
            await _reponse_json_erreur(send, 413, "Requête trop volumineuse (2 Mio maximum).")
            return

        corps = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            corps.extend(message.get("body", b""))
            if len(corps) > self.max_octets:
                await _reponse_json_erreur(send, 413, "Requête trop volumineuse (2 Mio maximum).")
                return
            if not message.get("more_body", False):
                break

        envoye = False

        async def receive_rejoue():
            nonlocal envoye
            if envoye:
                return await receive()
            envoye = True
            return {"type": "http.request", "body": bytes(corps), "more_body": False}

        await self.app(scope, receive_rejoue, send)


def _origines_autorisees(valeur: str | None = None) -> list[str]:
    """Origines autorisées, fournies par REYO_CORS_ORIGINS (séparées par des virgules)."""
    brute = os.getenv("REYO_CORS_ORIGINS", "") if valeur is None else valeur
    return [origine.strip().rstrip("/") for origine in brute.split(",") if origine.strip()]


_ORIGINES_CORS = _origines_autorisees()

app = FastAPI(title="ReYo")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ORIGINES_CORS,
    allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(LimiteurDebit)
app.add_middleware(LimiteurTailleCorps, max_octets=MAX_CORPS_OCTETS)

router = APIRouter(prefix="/api")


class RenderRequest(BaseModel):
    structure: Structure
    theme: str = "academic"


class ValidateRequest(BaseModel):
    texte: str = Field(alias="json", min_length=1, max_length=1_000_000)


class ValidateResponse(BaseModel):
    ok: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    structure: dict[str, Any] | None = None
    prompt_reparation: str | None = None


class PromptStructureResponse(BaseModel):
    version: str
    prompt: str


@router.get("/themes", response_model=dict[str, ThemeConfig])
def themes() -> dict[str, ThemeConfig]:
    return THEMES_PREDEFINIS


@router.get("/prompt-structure", response_model=PromptStructureResponse)
def prompt_structure() -> PromptStructureResponse:
    return PromptStructureResponse(version=PROMPT_STRUCTURE_VERSION, prompt=PROMPT_STRUCTURE)


@router.get("/schema")
def schema() -> dict[str, Any]:
    return Structure.model_json_schema()


@router.post("/validate", response_model=ValidateResponse)
def validate(req: ValidateRequest) -> ValidateResponse:
    resultat = valider_structure(req.texte)
    return ValidateResponse(
        ok=resultat.ok,
        errors=resultat.erreurs,
        warnings=resultat.avertissements,
        structure=resultat.structure.model_dump(mode="json") if resultat.structure else None,
        prompt_reparation=(
            construire_prompt_reparation(req.texte, resultat.erreurs) if not resultat.ok else None
        ),
    )


def _etat_service() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health")
def health() -> dict[str, str]:
    """Sonde interrogée par le frontend (base + /health)."""
    return _etat_service()


@app.get("/health", include_in_schema=False)
def health_racine() -> dict[str, str]:
    """Sonde du conteneur (Docker HEALTHCHECK), hors préfixe /api."""
    return _etat_service()


_CARACTERES_DANGEREUX = re.compile(r'[\x00-\x1f\x7f"\\/:*?<>|]')
_CARACTERES_ASCII = re.compile(r"[^A-Za-z0-9._-]")
_LONGUEUR_MAX_TIGE = 100


def _nom_fichier_sur(chemin: Path) -> str:
    """Nom de fichier utilisable dans un en-tête : pas de CR/LF, de guillemet ni de chemin."""
    nom = Path(chemin).name
    nom = _CARACTERES_DANGEREUX.sub("_", nom).strip(" ._") or "compte_rendu.docx"
    tige = nom[:-5] if nom.lower().endswith(".docx") else nom
    return f"{(tige.strip(' ._') or 'compte_rendu')[:_LONGUEUR_MAX_TIGE]}.docx"


def _entete_telechargement(nom: str) -> str:
    """En-tête RFC 6266 : repli ASCII pour les vieux clients + nom exact en filename*."""
    ascii_nom = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    ascii_nom = _CARACTERES_ASCII.sub("_", ascii_nom).strip(" ._") or "compte_rendu"
    if not ascii_nom.lower().endswith(".docx"):
        ascii_nom = f"{ascii_nom}.docx"
    return f'attachment; filename="{ascii_nom}"; filename*=UTF-8\'\'{quote(nom)}'


@router.post("/render")
def render(req: RenderRequest) -> Response:
    if req.theme not in THEMES_PREDEFINIS:
        raise HTTPException(422, f'theme inconnu: {req.theme}')
    r = DocxRenderer(req.structure, THEMES_PREDEFINIS[req.theme])
    buf = r.to_bytes()
    return Response(
        content=buf,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": _entete_telechargement(_nom_fichier_sur(r.filename))
        },
    )


app.include_router(router)


def _repertoire_static() -> Path | None:
    """Dossier du front compilé : REYO_STATIC_DIR, ./static (conteneur), ou le build local."""
    candidats: list[Path] = []
    if variable := os.getenv("REYO_STATIC_DIR", "").strip():
        candidats.append(Path(variable))
    racine = Path(__file__).resolve().parents[3]
    candidats += [racine / "static", racine / "frontend" / ".output" / "public"]
    return next((candidat for candidat in candidats if candidat.is_dir()), None)


def _page_accueil(repertoire: Path) -> Path | None:
    """index.html si présent, sinon la coquille SPA produite par le build TanStack Start."""
    for nom in ("index.html", "_shell.html"):
        page = repertoire / nom
        if page.is_file():
            return page
    return None


_REPERTOIRE_STATIQUE = _repertoire_static()
_PAGE_ACCUEIL = _page_accueil(_REPERTOIRE_STATIQUE) if _REPERTOIRE_STATIQUE else None

if _PAGE_ACCUEIL is not None:

    @app.get("/", include_in_schema=False)
    def page_accueil() -> FileResponse:
        return FileResponse(_PAGE_ACCUEIL, media_type="text/html")

else:
    logger.warning(
        "Aucun build du frontend trouvé : / ne servira pas l'interface. "
        "Lancez `npm --prefix frontend run build` ou renseignez REYO_STATIC_DIR."
    )

if _REPERTOIRE_STATIQUE is not None:
    app.mount("/", StaticFiles(directory=_REPERTOIRE_STATIQUE, html=True), name="static")
