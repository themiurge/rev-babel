"""FastAPI app: login, the course/lesson/game pages, and Slide Sync Lite.

See ADR 0013 for why login is a typed/picked name at all, ahead of the
avatar picker (ADR 0010) that is meant to replace it, and ADR 0015 for the
permanent-account and language-preference model.
"""

from __future__ import annotations

import hmac
import json
import os
import time
from typing import Callable

from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from rev_babel_web import (
    chat,
    db,
    decks,
    i18n,
    live,
    materials,
    python_helper,
    scheda_social,
    spid_game,
    tutor,
    vero_o_falso,
)

_HERE = os.path.dirname(__file__)
_WEB_ROOT = os.path.abspath(os.path.join(_HERE, "..", ".."))

SESSION_SECRET = os.environ.get("SESSION_SECRET")
if not SESSION_SECRET:
    raise RuntimeError(
        "SESSION_SECRET is not set. Copy .env.example to .env and fill it "
        "in (see docs/operations.md)."
    )

MAX_NAME_LENGTH = 60
SESSION_MAX_AGE_SECONDS = 24 * 60 * 60
COOKIE_SECURE = os.environ.get("WEB_COOKIE_SECURE", "true").lower() != "false"

LESSONS = [
    {
        "slug": "lezione-1",
        "title": "Lezione 1",
        "long_title": "La Tastiera e il Mouse",
        "url": "/course/lezione-1",
    },
    {
        "slug": "lezione-2",
        "title": "Lezione 2",
        "long_title": "Il proprio account",
        "url": "/course/lezione-2",
    },
    {
        "slug": "lezione-3",
        "title": "Lezione 3",
        "long_title": "Le email e i documenti",
        "url": "/course/lezione-3",
    },
    {
        "slug": "lezione-4",
        "title": "Lezione 4",
        "long_title": "Lo SPID e i servizi online",
        "url": "/course/lezione-4",
    },
    {
        "slug": "lezione-5",
        "title": "Lezione 5",
        "long_title": "Scrivere un documento",
        "url": "/course/lezione-5",
    },
    {
        "slug": "lezione-6",
        "title": "Lezione 6",
        "long_title": "L'intelligenza artificiale",
        "url": "/course/lezione-6",
    },
    {
        "slug": "lezione-7",
        "title": "Lezione 7",
        "long_title": "Programmare con Python",
        "url": "/course/lezione-7",
    },
    {
        "slug": "lezione-8",
        "title": "Lezione 8",
        "long_title": "I social network",
        "url": "/course/lezione-8",
    },
]

# Per-game sanity bounds on a reported score, so a stray or malicious
# postMessage can't write nonsense into the database. Not a leaderboard —
# each student sees only their own numbers, per docs/data-and-privacy.md.
LESSON1_GAMES = {
    "mouse": {
        "title": "Il mouse",
        "unit": "ms",
        "max_value": 60_000,
        "src": "/static/lessons/lezione-1/mouse/index.html",
    },
    "keyboard": {
        "title": "La tastiera",
        "unit": "s",
        "max_value": 3_600,
        "src": "/static/lessons/lezione-1/keyboard/index.html",
    },
}
LESSON2_GAMES = {
    "cifra": {
        "title": "Password in codice",
        "unit": "s",
        "max_value": 3_600,
        # A Jinja template, not a plain static file, so its own on-page
        # text can carry hover translations like the rest of the app.
        "src": "/games/cifra",
    },
}

LESSON3_GAMES = {
    "email": {
        "title": "Invia l'email!",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/email",
    },
}

# Opens in its own tab, full window, with its own side panes: no iframe, no
# score (the lesson page links straight to /games/spid).
LESSON4_GAMES = {
    "spid": {
        "title": "Entra con SPID!",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/spid",
        "new_tab": True,
    },
}

# A guided tutorial rather than a game: no score, its own tab.
LESSON5_GAMES = {
    "documento": {
        "title": "Scrivi un documento",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/documento",
        "new_tab": True,
    },
    "cv": {
        "title": "Il CV di Amina",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/cv",
        "new_tab": True,
    },
    # Not a tutorial: an external Google Doc the class edits together.
    "documento-condiviso": {
        "title": "Documento Condiviso",
        "unit": "s",
        "max_value": 3_600,
        "src": "https://docs.google.com/document/d/1Ai_MmoUuhVe1D8rtULGwo_gJczlI0gy-bwPyvg9fjTA/edit?usp=sharing",
        "new_tab": True,
    },
}

# The tutor chatbot: its own tab, no score (ADR 0018).
LESSON6_GAMES = {
    "tutor": {
        "title": "Impara a usare un chatbot",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/tutor",
        "new_tab": True,
    },
}

# Python in the browser plus the assistant: its own tab, no score (ADR 0019).
LESSON7_GAMES = {
    "python": {
        "title": "Python con l'assistente",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/python",
        "new_tab": True,
    },
}

# The take-home card: a printable page, its own tab, no score (ADR 0020).
LESSON8_GAMES = {
    "scheda": {
        "title": "Scheda da portare a casa",
        "unit": "s",
        "max_value": 3_600,
        "src": "/games/scheda-social",
        "new_tab": True,
    },
}

# Games with more than one difficulty: each mode gets its own score key
# (its own row in game_scores) so easy and hard are tracked separately,
# but they still share one lesson-page entry and one iframe.
GAME_MODES: dict[str, list[dict[str, str]]] = {
    "cifra": [
        {"key": "cifra_facile", "label": "Facile"},
        {"key": "cifra_difficile", "label": "Difficile"},
    ],
}

# Flat lookup across every lesson, for score validation - a game slug is
# unique across the whole site, not just within its own lesson. Mode
# keys validate against their base game's bounds.
GAMES = {**LESSON1_GAMES, **LESSON2_GAMES, **LESSON3_GAMES}
for _base_slug, _modes in GAME_MODES.items():
    for _mode in _modes:
        GAMES[_mode["key"]] = GAMES[_base_slug]

# Which games belong to which lesson, for the lesson page's link list.
LESSON_GAMES = {
    "lezione-1": LESSON1_GAMES,
    "lezione-2": LESSON2_GAMES,
    "lezione-3": LESSON3_GAMES,
    "lezione-4": LESSON4_GAMES,
    "lezione-5": LESSON5_GAMES,
    "lezione-6": LESSON6_GAMES,
    "lezione-7": LESSON7_GAMES,
    "lezione-8": LESSON8_GAMES,  # not added to GAMES (no score)
}


def _format_score(unit: str, value: float | None) -> str:
    if value is None:
        return "—"
    return f"{round(value)} ms" if unit == "ms" else f"{value:.1f} s"


class ScoreIn(BaseModel):
    game: str
    value: float = Field(gt=0)


class LanguageIn(BaseModel):
    language: str


# Slide Sync Lite's admin surface (/present, /admin/api/live/*) is gated on
# the Host header being the teacher-only capture host, with no further
# auth — a deliberate stopgap for today, same accepted risk as issue 0001
# (the capture host itself is still unprotected). See ADR 0014.
CAPTURE_HOST = os.environ.get("ECO_CAPTURE_HOST")


def _require_capture_host(request: Request) -> None:
    host = request.headers.get("host", "").split(":")[0]
    if CAPTURE_HOST and host != CAPTURE_HOST:
        raise HTTPException(
            status_code=403,
            detail=f"This page is only served on {CAPTURE_HOST}.",
        )


# Lesson 8's materials page writes what students see, so on top of the
# capture-host gate it honours an optional key (ADR 0020). Read through the
# module global at call time so tests can monkeypatch it.
MATERIALS_KEY = os.environ.get("MATERIALS_KEY", "")


def _materials_ok(request: Request) -> bool:
    return not MATERIALS_KEY or bool(request.session.get("materials_ok"))


def _require_materials_access(request: Request) -> None:
    _require_capture_host(request)
    if not _materials_ok(request):
        raise HTTPException(status_code=401, detail="Serve la chiave dei materiali.")


def _key_matches(key: str) -> bool:
    return bool(MATERIALS_KEY) and hmac.compare_digest(
        key.encode("utf-8"), MATERIALS_KEY.encode("utf-8")
    )


class MaterialFieldsIn(BaseModel):
    fields: dict[str, str] = Field(max_length=10)


class MaterialSkipIn(BaseModel):
    skipped: bool


class MaterialDeleteAllIn(BaseModel):
    confirm: str


def _material_call(func: Callable, *args):
    try:
        return func(*args)
    except materials.MaterialError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


def _slide_missing(slug: str, index: int) -> list[dict]:
    """Slots of the Italian slide that still have no usable file."""
    raw = decks.get_raw_slide(slug, index)
    if raw is None:
        return []
    missing = []
    for slot_id in sorted(materials.slots_in_html(raw.get("it", ""))):
        st = materials.status(slot_id)
        if st["file"] is None or st["skipped"]:
            missing.append(
                {"id": slot_id, "needed": (materials.slot(slot_id) or {}).get("needed", "")}
            )
    return missing


class LiveStartIn(BaseModel):
    file_id_or_url: str
    title: str
    slide_count: int = Field(gt=0)


class LiveStartLocalIn(BaseModel):
    deck_slug: str


class LiveGotoIn(BaseModel):
    index: int


class LiveStatusIn(BaseModel):
    status: str


class ChatIn(BaseModel):
    text: str


class TutorTurn(BaseModel):
    role: str
    text: str


class TutorIn(BaseModel):
    mission: str
    reply_lang: str
    message: str
    # Bounded here as well as in tutor.clean_history, so an oversized body is
    # refused before anything walks it.
    history: list[TutorTurn] = Field(default_factory=list, max_length=20)


class PythonHelpIn(BaseModel):
    step: str
    ask: str
    # Generous pydantic bounds refuse absurd bodies early (422); the exact
    # limits are enforced by python_helper.clean_* (400).
    question: str = Field(default="", max_length=python_helper.MAX_QUESTION * 2)
    code: str = Field(default="", max_length=python_helper.MAX_CODE * 2)
    error: str = Field(default="", max_length=python_helper.MAX_ERROR * 2)


app = FastAPI()
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="rev_babel_session",
    same_site="lax",
    https_only=COOKIE_SECURE,
    max_age=SESSION_MAX_AGE_SECONDS,
)
app.mount("/static", StaticFiles(directory=os.path.join(_WEB_ROOT, "static")), name="static")


# /ciac-ai*, /satc-ai*: standalone single-file HTML presentations, served as
# plain static files from apps/web/<folder>/ (index.html at /<slug>/).
def _mount_presentation(path: str, folder: str) -> None:
    # Relative redirect: behind the tunnel the app sees plain http, so the
    # mount's own absolute redirect would point at http://. It must be
    # registered before the mount.
    app.add_api_route(
        path,
        lambda: RedirectResponse(f"{path}/"),
        include_in_schema=False,
    )
    app.mount(
        path,
        StaticFiles(directory=os.path.join(_WEB_ROOT, folder), html=True, check_dir=False),
        name=folder,
    )


_mount_presentation("/ciac-ai", "ciac_ai")
_mount_presentation("/ciac-ai-2", "ciac_ai_2")
_mount_presentation("/satc-ai", "satc_ai")
_mount_presentation("/satc-ai-2", "satc_ai_2")
templates = Jinja2Templates(directory=os.path.join(_WEB_ROOT, "templates"))
# Busts the browser's cache for /static/style.css on every restart, so a CSS
# edit during a live session doesn't get served stale from cache.
templates.env.globals["static_version"] = str(int(time.time()))


def _current_student(request: Request) -> db.Student | None:
    student_id = request.session.get("student_id")
    if not student_id:
        return None
    return db.get_student(student_id)


def _current_name(request: Request) -> str | None:
    student = _current_student(request)
    return student["name"] if student else None


def _current_lang(request: Request) -> str:
    student = _current_student(request)
    if student is not None:
        return student["language"]
    cookie_lang = request.cookies.get("rev_babel_lang")
    if cookie_lang in i18n.LANGUAGES:
        return cookie_lang
    return "it"


def _translator(lang: str) -> Callable[[str], str]:
    return lambda text: i18n.translate(text, lang)


def _base_context(request: Request) -> dict:
    lang = _current_lang(request)
    return {
        "name": _current_name(request),
        "lessons": LESSONS,
        "lang": lang,
        "languages": i18n.LANGUAGES,
        "tr": _translator(lang),
    }


def _clean_name(raw: str) -> str | None:
    name = raw.strip()
    if not name or len(name) > MAX_NAME_LENGTH or not name.isprintable():
        return None
    return name


@app.get("/")
def welcome(request: Request):
    # mic.emiliovicari.com is the teacher-only host - there is no reason to
    # land on the student login page there. See ADR 0014/0016 for why
    # /present and /admin/* are already gated the same way.
    host = request.headers.get("host", "").split(":")[0]
    if CAPTURE_HOST and host == CAPTURE_HOST:
        return RedirectResponse("/present", status_code=303)
    if _current_name(request) is not None:
        return RedirectResponse("/course", status_code=303)
    context = _base_context(request)
    context.update({"error": None, "students": db.list_students()})
    return templates.TemplateResponse(request, "welcome.html", context)


@app.post("/welcome")
def submit_name(request: Request, name: str = Form(...)):
    clean = _clean_name(name)
    if clean is None:
        context = _base_context(request)
        context.update(
            {"error": "Scrivi il tuo nome per continuare.", "students": db.list_students()}
        )
        return templates.TemplateResponse(request, "welcome.html", context, status_code=400)
    existing_id = db.find_student_by_name(clean)
    if existing_id is not None:
        request.session["student_id"] = existing_id
    else:
        # A brand new account defaults to whatever language was last picked
        # in the always-visible dropdown - on this page, that is a plain
        # cookie, since nobody is logged in yet to own a DB row.
        default_lang = _current_lang(request)
        request.session["student_id"] = db.create_student(clean, language=default_lang)
    return RedirectResponse("/course", status_code=303)


@app.post("/login/{student_id}")
def login(request: Request, student_id: str):
    if db.get_student(student_id) is None:
        raise HTTPException(status_code=404)
    request.session["student_id"] = student_id
    return RedirectResponse("/course", status_code=303)


@app.post("/api/language")
def set_language(request: Request, body: LanguageIn, response: Response):
    if body.language != "it" and body.language not in i18n.LANGUAGES:
        raise HTTPException(status_code=400, detail="Unknown language.")
    student = _current_student(request)
    if student is not None:
        db.set_student_language(student["id"], body.language)
    response.set_cookie(
        "rev_babel_lang",
        body.language,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=False,
        samesite="lax",
        secure=COOKIE_SECURE,
    )
    return {"ok": True}


@app.get("/course")
def course(request: Request):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "course.html", _base_context(request))


@app.get("/course/{lesson_slug}")
def lesson_detail(request: Request, lesson_slug: str):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    lesson = next((lesson for lesson in LESSONS if lesson["slug"] == lesson_slug), None)
    if lesson is None:
        raise HTTPException(status_code=404)
    context = _base_context(request)
    context.update({"lesson": lesson, "games": LESSON_GAMES.get(lesson_slug, {})})
    return templates.TemplateResponse(request, "lesson.html", context)


@app.get("/course/{lesson_slug}/{game_slug}")
def lesson_game(request: Request, lesson_slug: str, game_slug: str):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    info = LESSON_GAMES.get(lesson_slug, {}).get(game_slug)
    if info is None:
        raise HTTPException(status_code=404)
    if info.get("new_tab"):
        return RedirectResponse(info["src"], status_code=303)
    student_id = request.session["student_id"]
    context = _base_context(request)
    modes = GAME_MODES.get(game_slug)
    if modes:
        score_displays = [
            {
                "key": mode["key"],
                "label": mode["label"],
                "best_display": _format_score(
                    info["unit"], db.personal_best(student_id, mode["key"])
                ),
                "last_display": _format_score(info["unit"], db.last_score(student_id, mode["key"])),
            }
            for mode in modes
        ]
    else:
        score_displays = [
            {
                "key": game_slug,
                "label": None,
                "best_display": _format_score(
                    info["unit"], db.personal_best(student_id, game_slug)
                ),
                "last_display": _format_score(info["unit"], db.last_score(student_id, game_slug)),
            }
        ]
    context.update(
        {
            "lesson_slug": lesson_slug,
            "game": game_slug,
            "info": info,
            "score_displays": score_displays,
        }
    )
    return templates.TemplateResponse(request, "game.html", context)


@app.get("/games/cifra")
def game_cifra(request: Request):
    context = _base_context(request)
    tr = context["tr"]
    context["cifra_strings_json"] = json.dumps(
        {
            "wrong": tr("Non è corretto, riprova.") or "Non è corretto, riprova.",
            "done": tr("Ce l'hai fatta!") or "Ce l'hai fatta!",
        }
    )
    return templates.TemplateResponse(request, "games/cifra.html", context)


@app.get("/games/email")
def game_email(request: Request):
    context = _base_context(request)
    tr = context["tr"]
    context["email_strings_json"] = json.dumps(
        {
            "check": tr("Controlla:") or "Controlla:",
            "fillAll": tr("Prima compila tutti i campi.") or "Prima compila tutti i campi.",
            "sent": tr("Email inviata!") or "Email inviata!",
            "done": tr("Ce l'hai fatta!") or "Ce l'hai fatta!",
        }
    )
    return templates.TemplateResponse(request, "games/email.html", context)


def _load_strings(*names: str) -> dict:
    """The shared editor strings plus one tutorial's own, as one dict."""
    merged: dict = {}
    for name in ("guided_editor_ui_strings.json", *names):
        with open(os.path.join(_HERE, name), encoding="utf-8") as f:
            merged.update(json.load(f))
    return merged


DOC_TUTORIAL_STRINGS = _load_strings("doc_tutorial_strings.json")
CV_TUTORIAL_STRINGS = _load_strings("cv_tutorial_strings.json")


def _guided_editor_page(request: Request, template: str, strings: dict):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    context = _base_context(request)
    context.update(
        {
            # "</" would end the <script> block this JSON is embedded in.
            "doc_strings_json": json.dumps(strings, ensure_ascii=False).replace("</", "<\\/"),
            "is_rtl": context["lang"] in i18n.RTL_LANGUAGES,
        }
    )
    return templates.TemplateResponse(request, template, context)


@app.get("/games/documento")
def game_documento(request: Request):
    return _guided_editor_page(request, "games/documento.html", DOC_TUTORIAL_STRINGS)


@app.get("/games/cv")
def game_cv(request: Request):
    return _guided_editor_page(request, "games/cv.html", CV_TUTORIAL_STRINGS)


SPID_SERVICES = {"fse", "comune", "inps", "scuola", "questura"}
_SPID_STRINGS_PATH = os.path.join(_HERE, "spid_game_strings.json")
with open(_SPID_STRINGS_PATH, encoding="utf-8") as _f:
    SPID_GAME_STRINGS = json.load(_f)
SPID_SERVICE_NAMES = {
    "fse": "Fascicolo sanitario",
    "comune": "Comune di Parma",
    "inps": "INPS",
    "scuola": "Iscrizioni scolastiche",
    "questura": "Prenotazioni Questura",
}


def _public_base(request: Request) -> str:
    """Where the student's phone can reach this app: the student host, never
    the protected teacher host, which a phone cannot open."""
    public = os.environ.get("ECO_PUBLIC_HOST")
    host = request.headers.get("host", "")
    if public and host.split(":")[0] == CAPTURE_HOST:
        return f"https://{public}"
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{scheme}://{host}"


class SpidChallengeIn(BaseModel):
    service: str


@app.get("/games/spid")
def game_spid(request: Request):
    student = _current_student(request)
    if student is None:
        return RedirectResponse("/", status_code=303)
    lang = _current_lang(request)
    context = _base_context(request)
    context.update(
        {
            # "</" would end the <script> block this JSON is embedded in.
            "spid_strings_json": json.dumps(SPID_GAME_STRINGS, ensure_ascii=False).replace(
                "</", "<\\/"
            ),
            "is_rtl": lang in i18n.RTL_LANGUAGES,
            "student_id": student["id"],
        }
    )
    return templates.TemplateResponse(request, "games/spid.html", context)


@app.post("/api/spid-game/challenge")
def spid_challenge_create(request: Request, body: SpidChallengeIn):
    student = _current_student(request)
    if student is None:
        raise HTTPException(status_code=401)
    if body.service not in SPID_SERVICES:
        raise HTTPException(status_code=400, detail="Unknown service.")
    challenge = spid_game.create(student["id"], SPID_SERVICE_NAMES[body.service])
    base = _public_base(request)
    url = f"{base}/spid/{challenge.code}"
    return {
        "code": challenge.code,
        "url": url,
        "display": url.split("://", 1)[1],
        "qr_svg": spid_game.qr_svg(url),
    }


@app.get("/api/spid-game/challenge/{code}")
def spid_challenge_status(request: Request, code: str):
    student = _current_student(request)
    if student is None:
        raise HTTPException(status_code=401)
    challenge = spid_game.get(code)
    if challenge is None or challenge.student_id != student["id"]:
        return {"state": "expired"}
    if challenge.state != spid_game.PENDING:
        # The computer has now seen the outcome: the code is spent.
        spid_game.consume(code)
    return {"state": challenge.state}


@app.get("/spid/{code}")
def spid_phone_page(request: Request, code: str):
    challenge = spid_game.get(code)
    usable = challenge is not None and challenge.state == spid_game.PENDING
    return templates.TemplateResponse(
        request,
        "spid_phone.html",
        {
            "code": code,
            "service": challenge.service if usable and challenge else "",
            "usable": usable,
            "decision": None,
        },
        status_code=200 if usable else 410,
    )


@app.post("/spid/{code}")
def spid_phone_decide(request: Request, code: str, decision: str = Form(...)):
    if decision not in ("approve", "reject"):
        raise HTTPException(status_code=400)
    challenge = spid_game.decide(code, approve=decision == "approve")
    if challenge is None:
        return templates.TemplateResponse(
            request,
            "spid_phone.html",
            {"code": code, "service": "", "usable": False, "decision": None},
            status_code=410,
        )
    return templates.TemplateResponse(
        request,
        "spid_phone.html",
        {"code": code, "service": challenge.service, "usable": False, "decision": decision},
    )


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/follow")
def follow(request: Request):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    context = _base_context(request)
    tr = context["tr"]
    follow_strings = {
        "live": tr("In diretta") or "In diretta",
        "waiting": tr("La lezione non è ancora iniziata.") or "La lezione non è ancora iniziata.",
        "reconnecting": tr("Riconnessione…") or "Riconnessione…",
        "viewLink": tr("Vedi su Google Slides") or "Vedi su Google Slides",
    }
    context["follow_strings_json"] = json.dumps(follow_strings)
    context["is_rtl"] = context["lang"] in i18n.RTL_LANGUAGES
    return templates.TemplateResponse(request, "follow.html", context)


@app.get("/api/live")
def live_state(request: Request):
    if _current_name(request) is None:
        raise HTTPException(status_code=401)
    return JSONResponse(live.get_state())


@app.get("/api/live/slide")
def live_local_slide(request: Request, index: int):
    if _current_name(request) is None:
        raise HTTPException(status_code=401)
    state = live.get_state()
    if state.get("source") != "local" or not state.get("deck_slug"):
        raise HTTPException(status_code=404)
    slide = decks.get_slide(state["deck_slug"], index, _current_lang(request))
    if slide is None:
        raise HTTPException(status_code=404)
    slide["it"] = materials.render_slots(slide["it"], "student")
    if slide.get("translated"):
        slide["translated"] = materials.render_slots(slide["translated"], "student")
    return JSONResponse(slide)


@app.get("/api/live/material/{slot_id}")
def live_material(request: Request, slot_id: str):
    if _current_name(request) is None:
        raise HTTPException(status_code=401)
    state = live.get_state()
    if (
        state.get("source") != "local"
        or state.get("status") != "live"
        or not state.get("deck_slug")
    ):
        raise HTTPException(status_code=404)
    raw = decks.get_raw_slide(state["deck_slug"], int(state.get("index") or 0))
    if raw is None:
        raise HTTPException(status_code=404)
    text = "\n".join(str(raw.get(k) or "") for k in decks.LANG_KEYS)
    if slot_id not in materials.slots_in_html(text):
        raise HTTPException(status_code=404)
    found = materials.file_for(slot_id)
    if found is None:
        raise HTTPException(status_code=404)
    path, mime = found
    return FileResponse(
        path,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/live/stream")
def live_stream(request: Request):
    if _current_name(request) is None:
        raise HTTPException(status_code=401)
    return StreamingResponse(
        live.sse_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/chat")
def chat_page(request: Request):
    if _current_name(request) is None:
        return RedirectResponse("/", status_code=303)
    context = _base_context(request)
    context["me"] = context["name"]
    context["is_rtl"] = context["lang"] in i18n.RTL_LANGUAGES
    return templates.TemplateResponse(request, "chat.html", context)


@app.get("/api/chat/stream")
def chat_stream(request: Request):
    if _current_name(request) is None:
        raise HTTPException(status_code=401)
    return StreamingResponse(
        chat.sse_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
def chat_post(request: Request, body: ChatIn):
    name = _current_name(request)
    if name is None:
        raise HTTPException(status_code=401)
    text = chat.clean_text(body.text)
    if text is None:
        raise HTTPException(status_code=400, detail="Invalid message.")
    return JSONResponse(chat.post(name, text))


@app.get("/games/tutor")
def game_tutor(request: Request):
    student = _current_student(request)
    if student is None:
        return RedirectResponse("/", status_code=303)
    lang = student["language"]
    context = _base_context(request)
    config = {
        "lang": lang,
        "rtl": lang in i18n.RTL_LANGUAGES,
        "langName": i18n.LANGUAGES.get(lang, ""),
        "live": tutor.is_live(),
        "maxLength": tutor.MAX_MESSAGE_LENGTH,
        "historyTurns": tutor.MAX_HISTORY_TURNS,
        "maxTurn": tutor.MAX_TURN_LENGTH,
        "content": tutor.localized(lang),
    }
    # "</" would end the <script> block this JSON is embedded in.
    context["tutor_json"] = json.dumps(config, ensure_ascii=False).replace("</", "<\\/")
    return templates.TemplateResponse(request, "games/tutor.html", context)


@app.post("/api/tutor")
def tutor_post(request: Request, body: TutorIn):
    student = _current_student(request)
    if student is None:
        raise HTTPException(status_code=401)
    if body.mission not in tutor.MISSIONS:
        raise HTTPException(status_code=400, detail="Unknown mission.")
    reply_lang = tutor.clean_reply_lang(body.reply_lang, student["language"])
    message = tutor.clean_text(body.message)
    history = tutor.clean_history([turn.model_dump() for turn in body.history])
    if reply_lang is None or message is None or history is None:
        raise HTTPException(status_code=400, detail="Invalid message.")
    status, payload = tutor.reply(
        student["id"], student["language"], body.mission, reply_lang, message, history
    )
    return JSONResponse(payload, status_code=status)


PYODIDE_DIR = os.path.join(_WEB_ROOT, "static", "vendor", "pyodide")


def _pyodide_installed() -> bool:
    return all(os.path.isfile(os.path.join(PYODIDE_DIR, n)) for n in python_helper.PYODIDE_FILES)


@app.get("/games/python")
def game_python(request: Request):
    if _current_student(request) is None:
        return RedirectResponse("/", status_code=303)
    context = _base_context(request)
    v = templates.env.globals["static_version"]
    config = {
        "live": tutor.is_live(),
        "pythonInstalled": _pyodide_installed(),
        "pyodideUrl": "/static/vendor/pyodide/",
        "workerUrl": f"/static/lessons/lezione-7/python/worker.js?v={v}",
        "runnerUrl": f"/static/lessons/lezione-7/python/runner.py?v={v}",
        "runTimeoutMs": 8000,
        "bootTimeoutMs": 120000,
        "limits": {
            "code": python_helper.MAX_CODE,
            "question": python_helper.MAX_QUESTION,
            "error": python_helper.MAX_ERROR,
            "editor": 3000,
        },
        "content": python_helper.page_content(),
    }
    # "</" would end the <script> block this JSON is embedded in.
    context["py_json"] = json.dumps(config, ensure_ascii=False).replace("</", "<\\/")
    return templates.TemplateResponse(request, "games/python.html", context)


@app.post("/api/python-helper")
def python_helper_post(request: Request, body: PythonHelpIn):
    student = _current_student(request)
    if student is None:
        raise HTTPException(status_code=401)
    if body.step not in python_helper.STEPS or body.ask not in python_helper.ASKS:
        raise HTTPException(status_code=400, detail="Unknown step or ask.")
    question = python_helper.clean_question(body.question)
    code = python_helper.clean_code(body.code)
    error = python_helper.clean_error(body.error)
    if question is None or code is None or error is None:
        raise HTTPException(status_code=400, detail="Invalid request.")
    if body.ask == "libera" and not question:
        raise HTTPException(status_code=400, detail="A question is needed.")
    status, payload = python_helper.reply(student["id"], body.step, body.ask, question, code, error)
    return JSONResponse(payload, status_code=status)


@app.get("/present")
def present(request: Request):
    _require_capture_host(request)
    return templates.TemplateResponse(
        request,
        "present.html",
        {"state_json": json.dumps(live.get_state()), "decks": decks.list_decks()},
    )


@app.post("/admin/api/live/start")
def admin_live_start(request: Request, body: LiveStartIn):
    _require_capture_host(request)
    return JSONResponse(live.start(body.file_id_or_url, body.title, body.slide_count))


@app.post("/admin/api/live/start_local")
def admin_live_start_local(request: Request, body: LiveStartLocalIn):
    _require_capture_host(request)
    deck = decks.get_deck(body.deck_slug)
    if deck is None:
        raise HTTPException(status_code=404, detail="Unknown deck.")
    slide_count = len(deck.get("slides", []))
    title = deck.get("title", body.deck_slug)
    return JSONResponse(live.start_local(body.deck_slug, title, slide_count))


@app.get("/admin/api/decks/{slug}/slides/{index}")
def admin_deck_slide(request: Request, slug: str, index: int):
    _require_capture_host(request)
    slide = decks.get_slide(slug, index, "it")
    if slide is None:
        raise HTTPException(status_code=404)
    slide["it"] = materials.render_slots(slide["it"], "admin")
    slide.update(decks.get_slide_meta(slug, index) or {})
    slide["missing"] = _slide_missing(slug, index)
    return JSONResponse(slide)


@app.get("/admin/api/live/notes")
def admin_live_notes(request: Request):
    _require_capture_host(request)
    state = live.get_state()
    slide = None
    if state.get("source") == "local" and state.get("deck_slug"):
        index = int(state.get("index") or 0)
        meta = decks.get_slide_meta(state["deck_slug"], index)
        if meta is not None:
            slide = {**meta, "missing": _slide_missing(state["deck_slug"], index)}
    return JSONResponse({"state": state, "slide": slide})


@app.get("/present/telecomando")
def present_remote(request: Request):
    _require_capture_host(request)
    return templates.TemplateResponse(request, "present_remote.html", {})


@app.post("/admin/api/live/goto")
def admin_live_goto(request: Request, body: LiveGotoIn):
    _require_capture_host(request)
    return JSONResponse(live.goto(body.index))


@app.post("/admin/api/live/status")
def admin_live_status(request: Request, body: LiveStatusIn):
    _require_capture_host(request)
    try:
        return JSONResponse(live.set_status(body.status))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/admin/api/live/end")
def admin_live_end(request: Request):
    _require_capture_host(request)
    return JSONResponse(live.end())


@app.get("/admin/api/live/count")
def admin_live_count(request: Request):
    _require_capture_host(request)
    return JSONResponse({"count": live.subscriber_count()})


@app.post("/api/scores")
def submit_score(request: Request, score: ScoreIn):
    student = _current_student(request)
    if student is None:
        raise HTTPException(status_code=401, detail="No active session.")
    game_info = GAMES.get(score.game)
    if game_info is None or score.value > game_info["max_value"]:
        raise HTTPException(status_code=400, detail="Unknown game or implausible score.")
    db.record_score(student["id"], score.game, score.value)
    return JSONResponse(
        {
            "best": db.personal_best(student["id"], score.game),
            "last": db.last_score(student["id"], score.game),
        }
    )


# ---- Lesson 8: materials page and API (capture host only, ADR 0020) ----


def _materials_page(request: Request, needs_key: bool, key_error: bool = False):
    return templates.TemplateResponse(
        request,
        "materials.html",
        {
            "needs_key": needs_key,
            "key_error": key_error,
            "key_configured": bool(MATERIALS_KEY),
        },
    )


@app.get("/materiali")
def materials_page(request: Request, k: str | None = None):
    _require_capture_host(request)
    if k is not None and MATERIALS_KEY:
        if _key_matches(k):
            request.session["materials_ok"] = True
            return RedirectResponse("/materiali", status_code=303)
        return _materials_page(request, needs_key=True, key_error=True)
    return _materials_page(request, needs_key=not _materials_ok(request))


@app.post("/materiali/chiave")
def materials_key(request: Request, key: str = Form("")):
    _require_capture_host(request)
    if _key_matches(key):
        request.session["materials_ok"] = True
        return RedirectResponse("/materiali", status_code=303)
    return _materials_page(request, needs_key=bool(MATERIALS_KEY), key_error=True)


@app.get("/admin/api/materials")
def admin_materials(request: Request):
    _require_materials_access(request)
    return JSONResponse({**materials.page_data(), "keyConfigured": bool(MATERIALS_KEY)})


@app.post("/admin/api/materials/delete-all")
def admin_materials_delete_all(request: Request, body: MaterialDeleteAllIn):
    _require_materials_access(request)
    if body.confirm != "ELIMINA":
        raise HTTPException(status_code=400, detail="Scrivi ELIMINA per confermare.")
    materials.delete_all()
    return JSONResponse({"ok": True})


@app.post("/admin/api/materials/{slot_id}/file")
async def admin_materials_upload(request: Request, slot_id: str):
    _require_materials_access(request)
    if materials.slot(slot_id) is None:
        raise HTTPException(status_code=404, detail="Materiale sconosciuto.")
    cap = materials.limit_for(slot_id)
    too_big = HTTPException(
        status_code=413, detail=f"File troppo grande: massimo {cap // 2**20} MB."
    )
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise too_big
    tmp = materials.new_tmp_path()
    try:
        total = 0
        with open(tmp, "wb") as out:
            async for chunk in request.stream():
                total += len(chunk)
                if total > cap:
                    raise too_big
                out.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="File vuoto.")
        status = await run_in_threadpool(_material_call, materials.store_upload, slot_id, tmp)
    finally:
        tmp.unlink(missing_ok=True)
    return JSONResponse(status)


@app.delete("/admin/api/materials/{slot_id}/file")
def admin_materials_delete_file(request: Request, slot_id: str):
    _require_materials_access(request)
    return JSONResponse(_material_call(materials.delete_file, slot_id))


@app.post("/admin/api/materials/{slot_id}/fields")
def admin_materials_fields(request: Request, slot_id: str, body: MaterialFieldsIn):
    _require_materials_access(request)
    return JSONResponse(_material_call(materials.set_fields, slot_id, body.fields))


@app.post("/admin/api/materials/{slot_id}/skip")
def admin_materials_skip(request: Request, slot_id: str, body: MaterialSkipIn):
    _require_materials_access(request)
    return JSONResponse(_material_call(materials.set_skipped, slot_id, body.skipped))


@app.get("/admin/materials/{slot_id}/file")
def admin_material_file(request: Request, slot_id: str):
    # Host gate only (no key): /present and the game run on the classroom PC.
    _require_capture_host(request)
    found = materials.file_for(slot_id, include_skipped=True)
    if found is None:
        raise HTTPException(status_code=404)
    path, mime = found
    return FileResponse(
        path,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )


# ---- Lesson 8: the game on the projector and the take-home card ----


@app.get("/vero-o-falso")
def vero_o_falso_page(request: Request):
    _require_capture_host(request)
    statuses = {st["id"]: st for st in materials.all_status()}
    config = vero_o_falso.page_config(
        statuses, lambda html_text: materials.render_slots(html_text, "admin")
    )
    game_json = json.dumps(config, ensure_ascii=False).replace("</", "<\\/")
    return templates.TemplateResponse(request, "games/vero_o_falso.html", {"game_json": game_json})


@app.get("/vero-o-falso/carte")
def vero_o_falso_cards(request: Request, copie: int = 3):
    _require_capture_host(request)
    return templates.TemplateResponse(
        request, "games/vero_o_falso_carte.html", vero_o_falso.cards_context(copie)
    )


@app.get("/games/scheda-social")
def game_scheda_social(request: Request, lang: str | None = None):
    host = request.headers.get("host", "").split(":")[0]
    if CAPTURE_HOST and host == CAPTURE_HOST:
        chosen = lang or "it"
    elif _current_student(request) is None:
        return RedirectResponse("/", status_code=303)
    else:
        chosen = _current_lang(request)
    return templates.TemplateResponse(
        request, "games/scheda_social.html", scheda_social.context(chosen)
    )
