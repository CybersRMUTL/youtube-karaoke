"""FastAPI backend for the YouTube Karaoke System (Stage + Remote Controller)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import random
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ai_vocal_service import (
    is_ai_available,
    is_busy as ai_is_busy,
    get_ai_status,
    get_chunk_path,
    load_manifest,
    set_priority_provider,
    trigger_ai_separation,
    warm_up,
)
from app.auth import (
    REMEMBER_COOKIE_NAME,
    REMEMBER_TTL_SEC,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    change_pin,
    create_remember_token,
    has_stale_remember,
    is_pin_fixed,
    is_remembered,
    create_session_token,
    get_host_pin,
    is_host_authenticated,
    guest_port,
    on_guest_port,
    require_host,
    verify_pin,
    verify_remember_token,
    verify_session_token,
)
from app import backup_service
from app import lyric_align_service
from app import whisper_align_service
from app.library_service import Library
from app import app_update, loudness_service, youtube_account, youtube_gate, ytdlp_version
from app import youtube_service as yt_settings
from app.lyrics_service import search_lrclib
from app.netinfo import primary_ip
from app.playlist_service import PlaylistService
from app.state_manager import KaraokeStateManager
from app.youtube_service import (
    VIDEO_HEIGHTS,
    set_song_hint_provider,
    clear_bad_subtitles,
    clear_custom_lyrics,
    get_custom_lyrics,
    mark_subtitles_bad,
    set_custom_lyrics,
    cached_video_height,
    download_state,
    get_video_height,
    is_upgrading,
    set_video_height,
    set_picture_upgrades,
    get_picture_upgrades,
    set_playlist_prefetch,
    get_playlist_prefetch,
    set_picture_sharpen,
    get_picture_sharpen,
    upgrade_picture,
    wants_sharper_picture,
    downloads_backing_off,
    ensure_media_cached,
    is_downloading,
    get_foreign_lyrics_mode,
    get_subtitles,
    invalidate_subtitles,
    is_media_cached,
    prefetch_media,
    search_songs,
    set_cache_protector,
    set_foreign_lyrics_mode,
    set_alignment_requester,
    validate_video_id,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


# The queue and the song on stage, kept so a restart (or a crash) loses nothing.
ROOM_PATH = yt_settings.CACHE_DIR / "room.json"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    youtube_account.clean_leftovers()
    set_song_hint_provider(_song_hint)
    # The AI worker always processes the song on stage first.
    set_priority_provider(state.current_playhead)
    set_alignment_requester(_request_lyric_alignment)
    set_cache_protector(lambda: set(state.room_video_ids()) | set(_playlist_songs))
    try:
        _remember_playlists(await playlist_service.list_playlists())
    except Exception as exc:
        print(f"[Playlist] reading playlists failed: {exc}", flush=True)
    if not os.environ.get("KARAOKE_SKIP_AI_WARMUP"):
        asyncio.get_running_loop().create_task(warm_up())
        # The lyric model too: loading it took ~10 s out of the first song's wait.
        asyncio.get_running_loop().create_task(_warm_up_lyric_model())
    restored = state.restore_room(ROOM_PATH)
    if restored:
        print(f"[Queue] คิวเดิมกลับมา {restored} เพลง (เพลงที่ค้างบนเวทีกลับไปอยู่หัวคิว)", flush=True)
    watcher = asyncio.get_running_loop().create_task(_keep_room_ready())
    backups = asyncio.get_running_loop().create_task(_backup_on_schedule())
    pin = get_host_pin()
    print(f"\n{'=' * 54}")
    print(f"  [HOST CONTROL PIN] : {pin}")
    if is_pin_fixed():
        print("  (มาจาก KARAOKE_ADMIN_PIN)")
    else:
        print("  (ใช้รหัสนี้ต่อทุกครั้งที่เปิดระบบ เปลี่ยนได้ที่ Control › ⚙ ตั้งค่า › ระบบ)")
    base = f"http://{_get_lan_ip()}:{os.environ.get('KARAOKE_PORT') or 8000}"
    print(f"  หน้าแรก   : {_page_url('home')}")
    print("  log       : .cache/logs/karaoke.log (ทุกข้อความที่ขึ้นในหน้าต่างนี้)")
    print(f"  ควบคุม    : {_page_url('control')}")
    print(f"  ขอเพลง    : {_page_url('join')}")
    if guest_port():
        print(f"              (พอร์ต {guest_port()} เปิดเฉพาะหน้าขอเพลง"
              f" · หน้าขอเพลงที่พอร์ต {os.environ.get('KARAOKE_PORT') or 8000} ยังใช้ได้)")
    print("  เวที(เครื่องนี้, ปรับคีย์ได้): http://localhost:"
          f"{os.environ.get('KARAOKE_PORT') or 8000}/stage")
    if _https_port():
        print(f"  เวที(เครื่องอื่น)         : {_page_url('stage')}")
        print(f"  HTTPS: {_https_mode} (เปลี่ยนได้ที่ ควบคุม > ตั้งค่า > ระบบ)"
              f" · ไม่ให้ขึ้นคำเตือน: ติดตั้ง {base}/ca.crt บนเครื่องที่ใช้")
    print(f"{'=' * 54}\n", flush=True)
    yield
    watcher.cancel()
    backups.cancel()
    state.save_room(force=True)


app = FastAPI(title="YouTube Karaoke System", version="1.0.0", lifespan=lifespan)
state = KaraokeStateManager()


def _compute_build_id() -> str:
    """Fingerprint of the frontend files this server process serves."""
    digest = hashlib.sha1()
    for path in sorted(STATIC_DIR.rglob("*")):
        if path.is_file() and path.suffix in {".html", ".js", ".css"}:
            digest.update(path.relative_to(STATIC_DIR).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


BUILD_ID = _compute_build_id()
# Every state snapshot carries it, so pages left open across a server update notice.
state.build_id = BUILD_ID


@app.middleware("http")
async def _revalidate_static(request: Request, call_next):
    response = await call_next(request)
    # Browsers must check with the server (cheap 304 via ETag) before reusing a cached
    # frontend file, so an updated stage.js / control.js is never silently stale.
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response
playlist_service = PlaylistService()
# Songs played here, so the ones still downloaded can be played again at once.
library = Library(
    Path(os.environ["KARAOKE_LIBRARY_FILE"])
    if os.environ.get("KARAOKE_LIBRARY_FILE")
    else BASE_DIR / ".cache" / "library.json"
)


class SongPayload(BaseModel):
    video_id: str = Field(..., min_length=6, max_length=20)
    title: str = "Untitled"
    channel: str = "YouTube"
    duration: int = 0
    duration_text: str = "--:--"
    thumbnail: str = ""
    is_karaoke: bool = False
    requested_by: str = Field(default="Host", max_length=40)
    play_now: bool = False
    is_guest: bool = False


class GuestSettingsPayload(BaseModel):
    enabled: bool


class AutoScorePayload(BaseModel):
    enabled: bool


class ReactionPayload(BaseModel):
    emoji: str = Field(max_length=8)
    name: str = Field(default="", max_length=40)


class VotePayload(BaseModel):
    queue_id: str = Field(max_length=64)
    device: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    stars: int = Field(ge=1, le=5)
    name: str = Field(default="", max_length=40)


class ForeignLyricsPayload(BaseModel):
    mode: Literal["en", "original"]


class VideoQualityPayload(BaseModel):
    height: int | None = None
    upgrades: bool | None = None  # sharper picture for songs already downloaded lower
    playlist_prefetch: bool | None = None  # download idle playlist songs in the background
    sharpen: bool | None = None  # coarse videos upscaled live on the Stage


class ListenModePayload(BaseModel):
    enabled: bool


class PlaylistCreatePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    from_queue: bool = False


class PlaylistRenamePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class PlaylistSongPayload(BaseModel):
    video_id: str = Field(..., min_length=6, max_length=20)
    title: str = "Untitled"
    channel: str = "YouTube"
    duration: int = 0
    duration_text: str = "--:--"
    thumbnail: str = ""
    is_karaoke: bool = False


class PlaylistPlayPayload(BaseModel):
    mode: Literal["replace", "append"] = "replace"
    shuffle: bool = False
    listen_mode: bool | None = None


class SongModePayload(BaseModel):
    is_karaoke: bool | None = None


class LoginPayload(BaseModel):
    pin: str = Field(..., min_length=1, max_length=64)
    remember: bool = False


class RememberPayload(BaseModel):
    remember: bool


class SfxPayload(BaseModel):
    effect: Literal[
        "applause",
        "cheer",
        "drumroll",
        "score",
        "horn",
        "bell",
        "buzzer",
        "laugh",
        "wow",
        "countdown",
        "whistle",
        "roar",
        "scream",
        "ovation",
    ]


class MovePayload(BaseModel):
    direction: Literal["up", "down", "top"]


class ReorderPayload(BaseModel):
    new_index: int = Field(..., ge=0)
    is_guest: bool = False
    requested_by: str | None = Field(default=None, max_length=40)


class PlaybackPayload(BaseModel):
    is_playing: bool | None = None
    seek_to: float | None = Field(default=None, ge=0.0)
    volume: float | None = Field(default=None, ge=0.0, le=1.0)


class AudioFxPayload(BaseModel):
    vocal_cut: bool | None = None
    vocal_cut_strength: float | None = Field(default=None, ge=0.0, le=1.0)
    guide_vocal: bool | None = None
    guide_vocal_level: float | None = Field(default=None, ge=0.0, le=1.5)
    pitch_semitones: int | None = Field(default=None, ge=-10, le=10)
    eq_preset: Literal["flat", "karaoke", "bass", "edm", "clear", "warm", "punch", "custom"] | None = None  # profiles: /api/eq-profiles
    eq_bands: list[float] | None = Field(default=None, min_length=5, max_length=5)
    audio_enhance: bool | None = None
    loudness_match: bool | None = None
    sfx_volume: float | None = Field(default=None, ge=0.0, le=1.5)


class LyricsPayload(BaseModel):
    mode: Literal["auto", "always", "off"] | None = None
    lang: str | None = None
    offset_ms: int | None = Field(default=None, ge=-60000, le=60000)
    lrc_id: int | None = None
    reset_lrc: bool = False
    duet_colors: bool | None = None
    line_style: Literal["alternate", "slide", "instant"] | None = None
    look: Literal["band", "classic"] | None = None
    lead_ms: int | None = Field(default=None, ge=0, le=1500)
    font_scale: float | None = Field(default=None, ge=1.0, le=3.0)  # lyric size, steps of 0.1
    band_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    band_opacity: int | None = Field(default=None, ge=0, le=100)


def _get_lan_ip() -> str:
    """The address phones should use: the one the server was started on (app.serve), else
    this machine's main network address."""
    served = os.environ.get("KARAOKE_SERVE_HOST", "")
    if served and served not in ("0.0.0.0", "127.0.0.1"):
        return served
    return primary_ip() or "127.0.0.1"


@app.get("/")
async def index_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#0b0d14"/>'
        '<path d="M32 14a8 8 0 0 1 8 8v12a8 8 0 0 1-16 0V22a8 8 0 0 1 8-8z" fill="#38bdf8"/>'
        '<path d="M20 32a12 12 0 0 0 24 0m-12 12v8m-7 0h14" stroke="#facc15" stroke-width="4" stroke-linecap="round" fill="none"/>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/stage")
async def stage_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "stage.html", headers={"Cache-Control": "no-store"})


@app.get("/control")
async def control_page(request: Request) -> FileResponse:
    if not is_host_authenticated(request):
        page = FileResponse(
            STATIC_DIR / "control_login.html",
            headers={"Cache-Control": "no-store"},
        )
        if has_stale_remember(request):  # the PIN changed: forget this device
            page.delete_cookie(key=REMEMBER_COOKIE_NAME, path="/")
        return page
    return FileResponse(
        STATIC_DIR / "control.html",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/login")
async def api_auth_login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
    client_ip = request.client.host if request.client else "unknown"
    if not verify_pin(payload.pin, client_ip=client_ip):
        raise HTTPException(status_code=401, detail="รหัส PIN ไม่ถูกต้อง")
    token = create_session_token()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SEC,
        path="/",
    )
    if payload.remember:
        _set_remember_cookie(response)
    return {"authenticated": True}


def _set_remember_cookie(response: Response) -> None:
    response.set_cookie(
        key=REMEMBER_COOKIE_NAME,
        value=create_remember_token(),
        httponly=True,
        samesite="lax",
        max_age=REMEMBER_TTL_SEC,
        path="/",
    )


@app.get("/api/auth/remember", dependencies=[Depends(require_host)])
async def api_auth_remember_status(request: Request) -> dict[str, Any]:
    """Whether this device remembers the passcode, and whether the PIN survives a restart."""
    return {"remembered": is_remembered(request), "pin_fixed": is_pin_fixed()}


@app.post("/api/auth/remember", dependencies=[Depends(require_host)])
async def api_auth_remember(payload: RememberPayload, response: Response) -> dict[str, Any]:
    """Remember (or forget) the passcode on this device until the PIN changes."""
    if payload.remember:
        _set_remember_cookie(response)
    else:
        response.delete_cookie(key=REMEMBER_COOKIE_NAME, path="/")
    return {"remembered": payload.remember, "pin_fixed": is_pin_fixed()}


@app.get("/api/youtube/account", dependencies=[Depends(require_host)])
async def api_youtube_account() -> dict[str, Any]:
    """Whether a YouTube account is connected (never the cookies themselves)."""
    return youtube_account.status()


@app.post("/api/youtube/account", dependencies=[Depends(require_host)])
async def api_youtube_account_connect(request: Request) -> dict[str, Any]:
    """The host's cookies.txt (exported from a signed-in YouTube tab) as the body."""
    body = await request.body()
    if len(body) > 1024 * 1024:
        raise HTTPException(status_code=413, detail="ไฟล์ใหญ่เกินไป (cookies.txt ปกติไม่ถึง 1 MB)")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="ไฟล์นี้ไม่ใช่ cookies.txt") from exc
    try:
        await asyncio.to_thread(youtube_account.save, text)
    except youtube_account.CookiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    youtube_gate.end_rest()  # YouTube sees a signed-in viewer now: try at once
    await _update_room_prep()
    return youtube_account.status()


class YoutubeBrowserPayload(BaseModel):
    browser: str


@app.get("/api/youtube/browsers", dependencies=[Depends(require_host)])
async def api_youtube_browsers() -> dict[str, Any]:
    """Browsers on the machine running karaoke that can open the sign-in page."""
    return {"browsers": await asyncio.to_thread(youtube_account.browsers), "profile": youtube_account.PROFILE}


@app.post("/api/youtube/account/open-signin", dependencies=[Depends(require_host)])
async def api_youtube_open_signin(payload: YoutubeBrowserPayload) -> dict[str, Any]:
    """Open YouTube's sign-in page on this machine, in a browser profile of its own."""
    try:
        await asyncio.to_thread(youtube_account.open_signin, payload.browser)
    except youtube_account.CookiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"เปิดเบราว์เซอร์ไม่ได้: {exc}") from exc
    return {"ok": True}


@app.post("/api/youtube/account/from-browser", dependencies=[Depends(require_host)])
async def api_youtube_from_browser(payload: YoutubeBrowserPayload) -> dict[str, Any]:
    """The host signed in in that window: take the login from it."""
    try:
        await asyncio.to_thread(youtube_account.import_from_browser, payload.browser)
    except youtube_account.CookiesError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    youtube_gate.end_rest()
    await _update_room_prep()
    return youtube_account.status()


@app.delete("/api/youtube/account", dependencies=[Depends(require_host)])
async def api_youtube_account_forget() -> dict[str, Any]:
    await asyncio.to_thread(youtube_account.forget)
    await _update_room_prep()
    return youtube_account.status()


@app.post("/api/youtube/retry-now", dependencies=[Depends(require_host)])
async def api_youtube_retry_now() -> dict[str, Any]:
    """End YouTube's rest and try the songs in line again at once (one request at a
    time, as always; a new refusal rests again, longer)."""
    youtube_gate.end_rest()
    await _update_room_prep()
    return {"ok": True}


@app.post("/api/auth/pin", dependencies=[Depends(require_host)])
async def api_auth_change_pin(request: Request, response: Response) -> dict[str, Any]:
    """A new random PIN. Every other device is logged out; this one stays in (and stays
    remembered if it was)."""
    remembered = is_remembered(request)
    try:
        pin = change_pin()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(),
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SEC,
        path="/",
    )
    if remembered:
        _set_remember_cookie(response)
    await state.broadcast({"type": "pin_changed"})
    return {"pin": pin, "remembered": remembered, "pin_fixed": False}


@app.post("/api/auth/logout")
async def api_auth_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=REMEMBER_COOKIE_NAME, path="/")  # leaving means forgetting
    return {"authenticated": False}


@app.get("/join")
async def join_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "join.html")


def _https_port() -> int:
    """The Stage's HTTPS port when app.serve runs one (0: none)."""
    try:
        return int(os.environ.get("KARAOKE_HTTPS_PORT") or 0)
    except ValueError:
        return 0


# Which pages use HTTPS (Control > settings > ระบบ). The HTTPS port has a certificate made
# on this machine, so a device that hasn't installed its CA sees a warning there once:
#   off   - nothing (the HTTPS port still answers)
#   stage - the Stage only, so another machine can shift the key (default)
#   host  - the Stage and Control: the PIN and the host's session are encrypted
#   all   - every page, guests' phones too
HTTPS_MODES = {
    "off": set(),
    "stage": {"stage"},
    "host": {"stage", "control"},
    "all": {"stage", "control", "join", "home"},
}
_PAGE_OF_PATH = {"/": "home", "/stage": "stage", "/control": "control", "/join": "join"}


def _initial_https_mode() -> str:
    saved = yt_settings.read_settings().get("https_mode")
    return saved if saved in HTTPS_MODES else "stage"


_https_mode = _initial_https_mode()


def _uses_https(page: str) -> bool:
    return bool(_https_port()) and page in HTTPS_MODES[_https_mode]


def _page_url(page: str, request: Request | None = None) -> str:
    """The address handed out for a page (links, QR codes, banner): HTTPS when the mode
    says so, else plain HTTP on the server's port. Not the address the request came in
    on: a page opened over HTTPS must not send phones there."""
    lan_ip = _get_lan_ip()
    path = "/" if page == "home" else f"/{page}"
    if page == "join" and guest_port():
        gp = guest_port()
        return f"http://{lan_ip}{'' if gp == 80 else f':{gp}'}/join"
    if _uses_https(page):
        return f"https://{lan_ip}:{_https_port()}{path}"
    if _https_port() and os.environ.get("KARAOKE_PORT"):
        return f"http://{lan_ip}:{os.environ['KARAOKE_PORT']}{path}"
    port = (request.url.port if request else None) or int(os.environ.get("KARAOKE_PORT") or 8000)
    scheme = (request.url.scheme if request else None) or "http"
    return f"{scheme}://{lan_ip}:{port}{path}"


def _http_base(request: Request) -> str:
    """Plain HTTP address of the server: /ca.crt must open before the CA is trusted."""
    port = os.environ.get("KARAOKE_PORT") or request.url.port or 8000
    return f"http://{_get_lan_ip()}:{port}"


@app.middleware("http")
async def _https_redirect(request: Request, call_next):
    """A page the mode puts on HTTPS, asked for over plain HTTP, moves there. Not on this
    machine (localhost is already a secure context and has no warning), and never
    /ca.crt or the API, so a device can always fetch the CA and open pages keep working."""
    page = _PAGE_OF_PATH.get(request.url.path)
    host = request.url.hostname or ""
    if (
        page
        and request.method == "GET"
        and request.url.scheme == "http"
        and _uses_https(page)
        and host not in ("localhost", "127.0.0.1", "::1")
    ):
        target = request.url.replace(scheme="https", port=_https_port())
        return RedirectResponse(str(target), status_code=307)
    return await call_next(request)


# What the guest port serves: the request page and what it uses. Any other page (home,
# Control, Stage) asked for there goes to the request page; host sign-in isn't there.
_GUEST_PORT_PATHS = ("/join", "/favicon.ico")
_GUEST_PORT_PREFIXES = ("/static/", "/api/")


@app.middleware("http")
async def _guest_port_gate(request: Request, call_next):
    if on_guest_port(request):
        path = request.url.path
        allowed = path in _GUEST_PORT_PATHS or (
            path.startswith(_GUEST_PORT_PREFIXES) and not path.startswith("/api/auth/")
        )
        if not allowed:
            if request.method == "GET" and not path.startswith("/api/"):
                return RedirectResponse("/join", status_code=307)
            return JSONResponse({"detail": "หน้านี้ไม่ได้เปิดบนพอร์ตสำหรับแขก"}, status_code=404)
    return await call_next(request)


@app.get("/api/network-info")
async def network_info(request: Request) -> dict[str, Any]:
    https_port = _https_port()
    return {
        "lan_ip": _get_lan_ip(),
        "port": int(os.environ.get("KARAOKE_PORT") or request.url.port or 8000),
        "home_url": _page_url("home", request),
        "stage_url": _page_url("stage", request),
        "control_url": _page_url("control", request),
        "join_url": _page_url("join", request),
        "https_port": https_port,
        "https_mode": _https_mode if https_port else "off",
        "ca_url": f"{_http_base(request)}/ca.crt" if https_port else None,
    }


@app.get("/ca.crt", include_in_schema=False)
async def ca_certificate() -> Response:
    """This machine's certificate authority (public part only), for a Stage machine to
    trust so the Stage's HTTPS page opens without a warning."""
    from app.tls import ca_cert_path

    path = ca_cert_path()
    if not _https_port() or not path.exists():
        raise HTTPException(status_code=404, detail="HTTPS is not on")
    return Response(
        content=path.read_bytes(),
        media_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="karaoke-ca.crt"'},
    )


@app.get("/api/qr.svg")
async def qr_svg(
    request: Request,
    target: Literal["join", "control"] = "join",
) -> Response:
    url = _page_url(target, request)

    img = qrcode.make(
        url,
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=8,
        border=2,
    )
    buf = io.BytesIO()
    img.save(buf)
    # The address in it follows the HTTPS mode, which can change while pages are open.
    return Response(content=buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=1, max_length=200),
    mode: Literal["auto", "karaoke", "original"] = "auto",
) -> dict[str, Any]:
    """Songs already on this machine first (they start at once and ask YouTube nothing),
    then YouTube's results (kept 7 days, so a repeated search asks nothing either).
    Every result says whether it is on this machine (on_machine)."""
    local = [] if yt_settings.video_id_from_link(q) else library.search(q, is_media_cached, mode=mode)
    try:
        found = await search_songs(q, mode=mode)
    except youtube_gate.YouTubeResting as exc:
        if not local:
            raise HTTPException(status_code=503, detail=f"{exc} (เพลงที่อยู่ในเครื่องยังค้นได้)") from exc
        found = {"query": q.strip(), "mode": mode, "youtube_failed": True, "results": []}
    except Exception as exc:
        if not local:
            raise HTTPException(status_code=502, detail=f"YouTube search failed: {exc}") from exc
        print(f"[Search] YouTube search failed, showing songs on this machine: {exc}", flush=True)
        found = {"query": q.strip(), "mode": mode, "youtube_failed": True, "results": []}
    seen = {s["video_id"] for s in local}
    from_youtube = [r for r in found.get("results") or [] if r.get("video_id") not in seen]
    for r in from_youtube:
        r["on_machine"] = is_media_cached(r["video_id"])
    results = [{**s, "on_machine": True} for s in local] + sorted(
        from_youtube, key=lambda r: not r["on_machine"]  # stable: YouTube's order otherwise
    )
    return {
        **found,
        "results": results,
        "on_machine": sum(1 for r in results if r["on_machine"]),
        "has_karaoke_match": bool(found.get("has_karaoke_match")) or any(s["is_karaoke"] for s in local),
    }


class LyricsCheckSong(BaseModel):
    video_id: str
    title: str = Field(default="", max_length=300)
    channel: str = Field(default="", max_length=200)
    duration: int = Field(default=0, ge=0)


class LyricsCheckPayload(BaseModel):
    songs: list[LyricsCheckSong] = Field(default_factory=list, max_length=40)  # 20 from YouTube + ours


_lyrics_found: dict[str, bool] = {}
_lyrics_check_sem = asyncio.Semaphore(4)


async def _has_synced_lyrics(song: LyricsCheckSong) -> bool:
    """Search result → are there synced lyrics for it? From LRCLIB only (no download),
    so the host can see it before adding the song."""
    if song.video_id in _lyrics_found:
        return _lyrics_found[song.video_id]
    async with _lyrics_check_sem:
        try:
            hits = await search_lrclib(
                song.title, target_duration=song.duration or None, target_artist=song.channel
            )
        except Exception:
            return False  # not cached: try again next time
    found = bool(hits)
    if len(_lyrics_found) > 2000:
        _lyrics_found.clear()
    _lyrics_found[song.video_id] = found
    return found


@app.post("/api/lyrics/check")
async def api_lyrics_check(payload: LyricsCheckPayload) -> dict[str, Any]:
    """{video_id: "synced"|"lrc"|"yt"|"auto"|"none"} for search results. A song the room
    already checked in full (audio included) uses that answer."""
    songs = []
    for s in payload.songs:
        try:
            validate_video_id(s.video_id)
        except ValueError:
            continue
        songs.append(s)
    known = {s.video_id: state.subtitle_status[s.video_id] for s in songs if s.video_id in state.subtitle_status}
    for s in songs:  # lyrics kept on disk from an earlier play (also after a restart)
        if s.video_id not in known and (kept := yt_settings.saved_lyrics(s.video_id)):
            known[s.video_id] = _subtitle_kind(kept)
    rest = [s for s in songs if s.video_id not in known]
    found = await asyncio.gather(*(_has_synced_lyrics(s) for s in rest))
    quick = {s.video_id: ("lrc" if f else "none") for s, f in zip(rest, found)}
    if len(state.subtitle_hint) > 2000:
        state.subtitle_hint.clear()
    state.subtitle_hint.update(quick)
    return {"status": {**known, **quick}}


@app.get("/api/subtitles/{video_id}")
async def api_subtitles(
    video_id: str,
    lang: str | None = Query(default=None, max_length=20),
    lrc_id: int | None = Query(default=None),
) -> dict[str, Any]:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        on_stage = bool(state.current_song) and state.current_song["video_id"] == video_id
        return await get_subtitles(video_id, lang=lang, lrc_id=lrc_id, urgent=on_stage)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Subtitle extraction failed: {exc}") from exc


class BadSubtitlesPayload(BaseModel):
    source_key: str = Field(..., min_length=1, max_length=80)


async def _resubtitle(video_id: str) -> dict[str, Any]:
    """After a wrong-subtitle mark (or its removal): forget the room's hand-picked LRC for
    the song playing, have open pages load its lyrics again, and return what is found now."""
    _subtitles_changed(video_id)
    if state.current_song and state.current_song["video_id"] == video_id and state.lyrics.get("lrc_id"):
        state.lyrics["lrc_id"] = None
        await state.broadcast()
    await state.broadcast({"type": "ai_vocal_ready", "video_id": video_id})
    result = await get_subtitles(video_id)
    return {k: v for k, v in result.items() if k != "lines"} | {"lines": len(result.get("lines") or [])}


@app.post("/api/subtitles/{video_id}/bad", dependencies=[Depends(require_host)])
async def api_mark_subtitles_bad(video_id: str, payload: BadSubtitlesPayload) -> dict[str, Any]:
    """The host says this song's subtitles don't match it: that source is never used for
    the song again, and the next best one is looked for now."""
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mark_subtitles_bad(video_id, payload.source_key)
    return await _resubtitle(video_id)


@app.delete("/api/subtitles/{video_id}/bad", dependencies=[Depends(require_host)])
async def api_clear_subtitles_bad(video_id: str) -> dict[str, Any]:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_bad_subtitles(video_id)
    return await _resubtitle(video_id)


class CustomLyricsPayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=25000)


@app.get("/api/lyrics/{video_id}/custom")
async def api_get_custom_lyrics(video_id: str) -> dict[str, Any]:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"video_id": video_id, "text": get_custom_lyrics(video_id) or ""}


@app.post("/api/lyrics/{video_id}/custom", dependencies=[Depends(require_host)])
async def api_set_custom_lyrics(video_id: str, payload: CustomLyricsPayload) -> dict[str, Any]:
    """Save host-pasted plain (or LRC) lyrics and align them to the song's vocals."""
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_custom_lyrics(video_id, payload.text)
    _request_lyric_alignment(video_id)
    return await _resubtitle(video_id)


@app.delete("/api/lyrics/{video_id}/custom", dependencies=[Depends(require_host)])
async def api_clear_custom_lyrics(video_id: str) -> dict[str, Any]:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_custom_lyrics(video_id)
    return await _resubtitle(video_id)


@app.get("/api/lyrics/search")
async def api_lyrics_search(
    q: str = Query(..., min_length=1, max_length=200),
    duration: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    try:
        candidates = await search_lrclib(q, target_duration=duration)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lyrics search failed: {exc}") from exc
    return {
        "results": [
            {
                "id": c["id"],
                "track_name": c["track_name"],
                "artist_name": c["artist_name"],
                "duration": c["duration"],
                "duration_match": c["duration_match"],
                "duration_diff": c["duration_diff"],
            }
            for c in candidates
        ]
    }


async def _broadcast_ai_chunk(video_id: str, chunk: dict[str, Any]) -> None:
    await state.broadcast({"type": "ai_chunk_ready", "video_id": video_id, "chunk": chunk})
    _listen_ahead(video_id)


_listening_ahead: set[str] = set()


def _listen_ahead(video_id: str) -> None:
    """Let the lyric model listen to the part of the song already separated, so that once
    the last chunk is done only that chunk is left to listen to."""
    if video_id in _listening_ahead or not lyric_align_service.is_available():
        return
    if lyric_align_service.get_emissions_path(video_id).exists():
        return
    _listening_ahead.add(video_id)

    async def _run() -> None:
        try:
            async with _alignment_lock:
                await asyncio.to_thread(lyric_align_service.compute_emissions, video_id)
        except Exception as exc:
            print(f"[Lyric Align] {video_id}: listening ahead failed: {exc}", flush=True)
        finally:
            _listening_ahead.discard(video_id)

    asyncio.get_running_loop().create_task(_run())


def _queue_ai(video_id: str, background: bool = False) -> None:
    trigger_ai_separation(
        video_id, on_ready=_broadcast_ai_ready, on_chunk=_broadcast_ai_chunk, background=background
    )


def _subtitles_changed(video_id: str) -> None:
    invalidate_subtitles(video_id)
    # Re-check what the queue shows: the audio check may now accept or reject lyrics.
    state.subtitle_status.pop(video_id, None)


def _subtitle_kind(result: dict[str, Any]) -> str:
    if not result.get("has_subtitles"):
        return "none"
    source = result.get("source")
    if source == "description":
        return "synced"
    if source == "lrclib":
        return "synced" if "pronunciation_aligned" in result else "lrc"
    if source == "youtube_manual":
        return "yt"
    return "auto"


_SUBTITLE_WATCH_INTERVAL_S = 2.0
_READY_AHEAD = 3  # queued songs kept downloaded (and separated) before their turn


def _prepare_upcoming() -> None:
    """Have the next songs downloaded and AI-separated before they play, whatever way they
    entered the queue (request, playlist, mode change) and even if a prefetch failed."""
    upcoming = state.room_video_ids()[: _READY_AHEAD + 1]
    for vid in upcoming:
        if not is_media_cached(vid):
            prefetch_media(vid)
    # Listen mode too: the separated vocals are what the lyrics are timed against.
    songs = ([state.current_song] if state.current_song else []) + list(state.queue)
    for song in songs[: _READY_AHEAD + 1]:
        # Only once the prefetch has the video: separation would otherwise download it
        # itself, every 2 s, past the prefetch's wait after "confirm you're not a bot".
        if not song.get("is_karaoke") and is_media_cached(song["video_id"]):
            _queue_ai(song["video_id"])  # no-op when done or already queued


# Playlist songs: video_id -> is_karaoke (already without vocals: nothing to separate).
_playlist_songs: dict[str, bool] = {}
_PLAYLIST_DOWNLOAD_GAP_S = (60.0, 180.0)  # between playlist downloads, at random: many in a row look like a bot
_next_playlist_download = 0.0  # monotonic time the next playlist song may download


def _remember_playlists(playlists: list[dict[str, Any]]) -> None:
    global _playlist_songs
    _playlist_songs = {
        str(s["video_id"]): bool(s.get("is_karaoke"))
        for p in playlists
        for s in p.get("songs") or []
        if s.get("video_id")
    }


def _song_prepared(video_id: str, is_karaoke: bool) -> bool:
    """Downloaded, separated and listened to: playing it starts with synced lyrics."""
    if not is_media_cached(video_id):
        return False
    if is_karaoke or not is_ai_available():
        return True
    if not get_ai_status(video_id)["ready"]:
        return False
    return (
        not lyric_align_service.is_available()
        or lyric_align_service.get_emissions_path(video_id).exists()
    )


def _prepare_playlist_song() -> None:
    """While the room has nothing left to prepare, get one playlist song ready, a step at
    a time (download, separate, listen), so that queuing it later costs no waiting."""
    global _next_playlist_download
    if is_downloading() or ai_is_busy() or _alignment_jobs or _listening_ahead:
        return  # the room's work (or the previous playlist step) comes first
    room = set(state.room_video_ids())
    for vid, karaoke in list(_playlist_songs.items()):
        if vid in room or _song_prepared(vid, karaoke):
            continue
        if not is_media_cached(vid):
            if not get_playlist_prefetch():
                continue  # don't hit YouTube in the background unless host turned it on
            now = time.monotonic()
            if downloads_backing_off() or now < _next_playlist_download:
                continue  # songs already downloaded can still be separated meanwhile
            _next_playlist_download = now + random.uniform(*_PLAYLIST_DOWNLOAD_GAP_S)
            prefetch_media(vid)
            return
        if not karaoke and not get_ai_status(vid)["ready"]:
            _queue_ai(vid, background=True)  # listening follows when separation is done
            return
        _request_lyric_alignment(vid)
        return


def _prep_step(song: dict[str, Any], position: int) -> dict[str, Any]:
    """What is being done to get a room song ready, for its queue row: download,
    separate vocals (chunks done of all), listen to the singing, check its lyrics, ready.
    position: 0 for the song playing (or first in line), 1 for the next, ..."""
    vid = song["video_id"]
    karaoke = bool(song.get("is_karaoke"))
    dl = download_state(vid)
    if dl is not None:
        kind, wait = dl
        if kind == "waiting" and position > _READY_AHEAD:
            return {"step": "later"}  # prepared when it comes within the next few
        step = {"step": "download" if kind != "retry" else "retry", "wait": wait}
        if kind == "queued":
            step["queued"] = True  # behind another download (one at a time)
        return step
    if karaoke:
        return {"step": "ready"}
    if is_ai_available():
        manifest = load_manifest(vid)
        if not (manifest and manifest.get("complete")):
            chunks = (manifest or {}).get("chunks") or []
            if not chunks and position > _READY_AHEAD:
                return {"step": "later"}
            return {
                "step": "separate",
                "done": sum(1 for c in chunks if c.get("done")),
                "total": len(chunks),
            }
        if lyric_align_service.is_available() and not lyric_align_service.get_emissions_path(vid).exists():
            return {"step": "listen"}
    if vid not in state.subtitle_status:
        rest = youtube_gate.resting_for()
        if rest > 0:  # downloaded and playable; only its lyrics may wait for YouTube
            return {"step": "lyrics", "wait": int(rest)}
        return {"step": "lyrics"}
    return {"step": "ready"}


def _room_prep() -> dict[str, dict[str, Any]]:
    songs = ([state.current_song] if state.current_song else []) + list(state.queue)
    out: dict[str, dict[str, Any]] = {}
    for i, song in enumerate(songs):
        vid = song["video_id"]
        if vid not in out:
            try:
                step = _prep_step(song, i)
                if step["step"] not in ("download", "retry", "later"):
                    height = cached_video_height(vid)
                    if height:
                        step["height"] = height
                    if is_upgrading(vid):
                        step["sharpening"] = True
                out[vid] = step
            except Exception:
                pass
    return out


_last_played_queue_id: str | None = None


def _note_song_played() -> None:
    """Each song that starts on stage goes into the play history ("เคยเล่น")."""
    global _last_played_queue_id
    song = state.current_song
    if not song or song.get("queue_id") == _last_played_queue_id:
        return
    _last_played_queue_id = song.get("queue_id")
    library.record(song, played=True)


_SHARPEN_AHEAD = 6  # songs in line whose picture is brought up to the chosen quality


def _sharpen_upcoming() -> None:
    """Songs in line downloaded at a lower quality get a sharper picture, one download at a
    time. Never the song playing: Stage is reading that file."""
    playing = state.current_song["video_id"] if state.current_song else None
    for song in list(state.queue)[:_SHARPEN_AHEAD]:
        vid = song["video_id"]
        if vid != playing and wants_sharper_picture(vid):
            upgrade_picture(
                vid,
                lambda v: not (state.current_song and state.current_song["video_id"] == v),
            )


def _song_hint(video_id: str) -> dict[str, Any] | None:
    """A song's title, channel and length from the room or the library (no YouTube)."""
    for song in [state.current_song, *state.queue]:
        if song and song.get("video_id") == video_id:
            return song
    return library.get(video_id)


def _youtube_notice() -> dict[str, Any] | None:
    notice = youtube_gate.notice()
    account = youtube_account.status()
    if notice is None and not account.get("expired"):
        return None
    return {**(notice or {}), "account": account.get("connected", False), "expired": account.get("expired", False)}


async def _update_room_prep() -> None:
    prep = _room_prep()
    notice = _youtube_notice()
    if prep != state.prep_status or notice != state.youtube_notice:
        state.prep_status = prep
        state.youtube_notice = notice
        await state.broadcast()


_hint_pending: set[str] = set()
_hint_retry_at: dict[str, float] = {}  # LRCLIB didn't answer: not before this (monotonic)
_HINT_RETRY_S = 60.0


async def _hint_room_lyrics() -> None:
    """A first answer for every song in the room, shown until the full check has one:
    lyrics kept on disk from an earlier play, else LRCLIB's search (as for search results).
    Neither asks YouTube, so it covers songs too far down the queue to be downloaded yet,
    and songs added from a playlist or the history."""
    songs = ([state.current_song] if state.current_song else []) + list(state.queue)
    changed = False
    for song in songs:
        vid = song["video_id"]
        if vid in state.subtitle_status or vid in state.subtitle_hint or vid in _hint_pending:
            continue
        if time.monotonic() < _hint_retry_at.get(vid, 0.0):
            continue
        kept = yt_settings.saved_lyrics(vid)
        if kept:
            state.subtitle_hint[vid] = _subtitle_kind(kept)
            changed = True
            continue
        _hint_pending.add(vid)
        asyncio.get_running_loop().create_task(_hint_from_lrclib(song))
    if changed:
        await state.broadcast()


async def _hint_from_lrclib(song: dict[str, Any]) -> None:
    vid = song["video_id"]
    try:
        probe = LyricsCheckSong(
            video_id=vid,
            title=str(song.get("title") or "")[:300],
            channel=str(song.get("channel") or "")[:200],
            duration=max(0, int(song.get("duration") or 0)),
        )
        found = await _has_synced_lyrics(probe)
        if vid not in _lyrics_found:
            _hint_retry_at[vid] = time.monotonic() + _HINT_RETRY_S  # LRCLIB didn't answer
            return
        if vid not in state.subtitle_status and vid not in state.subtitle_hint:
            state.subtitle_hint[vid] = "lrc" if found else "none"
            await state.broadcast()
    except Exception as exc:
        print(f"[Subtitles] LRCLIB check for {vid} failed: {exc}", flush=True)
    finally:
        _hint_pending.discard(vid)


_SUBTITLE_RETRY_S = (60, 180, 600, 1800)


async def _keep_room_ready() -> None:
    """Every couple of seconds: prepare upcoming songs, then find out (one song at a time)
    whether each song in the room has subtitles, so the queue can show it."""
    failures: dict[str, int] = {}
    limited_until: dict[str, float] = {}  # YouTube limiting us: check this song again later
    while True:
        await asyncio.sleep(_SUBTITLE_WATCH_INTERVAL_S)
        try:
            _note_song_played()
        except Exception as exc:
            print(f"[Library] noting the song played failed: {exc}", flush=True)
        try:
            await state.announce_rating_if_open()
        except Exception as exc:
            print(f"[Rating] announcing failed: {exc}", flush=True)
        state.save_room()  # the song on stage too, so a crash puts it back at the top of the queue
        try:
            _prepare_upcoming()
        except Exception as exc:
            print(f"[Queue] preparing upcoming songs failed: {exc}", flush=True)
        try:
            _sharpen_upcoming()
        except Exception as exc:
            print(f"[Video] sharper pictures failed: {exc}", flush=True)
        try:
            await _update_room_prep()
        except Exception as exc:
            print(f"[Queue] preparation status failed: {exc}", flush=True)
        try:
            await _hint_room_lyrics()
        except Exception as exc:
            print(f"[Subtitles] quick check failed: {exc}", flush=True)
        todo = [
            v
            for v in state.room_video_ids()
            if v not in state.subtitle_status
            # After its download: the download keeps the song's details (no second
            # request for them), and a subtitle file is never asked for while the video
            # is still coming down. During a rest the check still runs: lyrics kept on
            # this machine need nothing from YouTube, and one that does is answered
            # "ask later" by the gate without a request.
            and is_media_cached(v)
            and time.monotonic() >= limited_until.get(v, 0.0)
        ]
        if not todo:
            try:
                _prepare_playlist_song()
            except Exception as exc:
                print(f"[Playlist] preparing songs failed: {exc}", flush=True)
            continue
        vid = todo[0]
        try:
            result = await get_subtitles(vid)
        except Exception as exc:
            # Try again later, longer each time (never give up for good: the song would
            # sit at "lyrics" for the rest of the night).
            failures[vid] = failures.get(vid, 0) + 1
            wait = _SUBTITLE_RETRY_S[min(failures[vid], len(_SUBTITLE_RETRY_S)) - 1]
            limited_until[vid] = time.monotonic() + wait
            print(f"[Subtitles] status check failed for {vid} (next in {wait}s): {exc}", flush=True)
            continue
        if result.get("limited"):
            limited_until[vid] = time.monotonic() + 180
            continue
        kind = _subtitle_kind(result)
        if state.subtitle_status.get(vid) != kind:
            state.subtitle_status[vid] = kind
            await state.broadcast()


async def _broadcast_ai_ready(video_id: str) -> None:
    # A fresh vocal map can re-time LRC lyrics, so drop stale subtitle results.
    _subtitles_changed(video_id)
    await state.broadcast({"type": "ai_vocal_ready", "video_id": video_id})
    _request_lyric_alignment(video_id)


async def _warm_up_lyric_model() -> None:
    try:
        await asyncio.to_thread(lyric_align_service.warm_up)
    except Exception as exc:
        print(f"[Lyric Align] Model warm-up failed: {exc}", flush=True)


_alignment_jobs: set[str] = set()
_alignment_lock = asyncio.Lock()


def _request_lyric_alignment(video_id: str) -> None:
    """Start pronunciation alignment + Whisper vocal transcription (once), in the background."""
    if video_id in _alignment_jobs:
        return
    need_ctc = (
        lyric_align_service.is_available()
        and not lyric_align_service.get_emissions_path(video_id).exists()
    )
    need_whisper = (
        whisper_align_service.is_available()
        and not whisper_align_service.get_transcript_path(video_id).exists()
    )
    if not need_ctc and not need_whisper:
        return
    _alignment_jobs.add(video_id)
    asyncio.get_running_loop().create_task(_run_lyric_alignment(video_id))


async def _run_lyric_alignment(video_id: str) -> None:
    try:
        updated = False
        async with _alignment_lock:  # one song at a time: the models are large
            if (
                lyric_align_service.is_available()
                and not lyric_align_service.get_emissions_path(video_id).exists()
            ):
                if await asyncio.to_thread(lyric_align_service.compute_emissions, video_id):
                    updated = True
            if (
                whisper_align_service.is_available()
                and not whisper_align_service.get_transcript_path(video_id).exists()
            ):
                if await asyncio.to_thread(whisper_align_service.transcribe_vocals, video_id):
                    updated = True
        if updated:
            # Subtitles re-time / fuse from the audio; open Stage/Control pages reload them.
            _subtitles_changed(video_id)
            await state.broadcast({"type": "ai_vocal_ready", "video_id": video_id})
    except Exception as exc:
        print(f"[Lyric Align] {video_id} failed: {exc}", flush=True)
    finally:
        _alignment_jobs.discard(video_id)


@app.get("/api/loudness/{video_id}")
async def api_loudness(video_id: str) -> dict[str, Any]:
    """How much the Stage turns this song, and its AI music, up or down so every song
    plays at the same loudness. Measured from the video already here; YouTube is not asked."""
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(loudness_service.loudness, video_id)


@app.get("/api/ai-status/{video_id}")
async def api_ai_status(video_id: str, trigger: bool = False) -> dict[str, Any]:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    st = get_ai_status(video_id)
    if trigger and st["available"] and not st["ready"] and not st["processing"]:
        _queue_ai(video_id)
        st["processing"] = True
    return st


@app.get("/api/instrumental/{video_id}/chunk/{index}")
async def api_instrumental_chunk(
    video_id: str,
    index: int,
    stem: Literal["inst", "vocals"] = Query(default="inst"),
) -> FileResponse:
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    manifest = load_manifest(video_id)
    chunk = next(
        (c for c in (manifest or {}).get("chunks", []) if c["index"] == index and c.get("done")),
        None,
    )
    path = get_chunk_path(video_id, index, stem)
    if chunk is None or not path.exists():
        raise HTTPException(status_code=404, detail="AI instrumental chunk not ready yet")
    # Chunks never change once written (the manifest is reset if the model/audio changes).
    return FileResponse(path, media_type="audio/flac", headers={"Cache-Control": "no-cache"})


@app.get("/api/stream/{video_id}")
async def api_stream(video_id: str) -> FileResponse:
    """Same-origin MP4 stream with Range support for HTML5 <video> & Web Audio API."""
    try:
        validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        media_path = await ensure_media_cached(video_id, urgent=True)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Stream download failed: {exc}") from exc

    return FileResponse(
        media_path,
        media_type="video/mp4",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/state")
async def api_get_state() -> dict[str, Any]:
    return state.snapshot()


@app.post("/api/queue/add")
async def api_queue_add(payload: SongPayload, request: Request) -> dict[str, Any]:
    try:
        validate_video_id(payload.video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.is_guest:
        if not state.guest_requests_enabled:
            raise HTTPException(status_code=403, detail="Guest song requests are currently disabled")
    else:
        require_host(request)
    prefetch_media(payload.video_id)
    if not payload.is_karaoke:
        _queue_ai(payload.video_id)
    library.record(payload.model_dump())
    return await state.enqueue(
        payload.model_dump(exclude={"play_now", "is_guest"}),
        play_now=False if payload.is_guest else payload.play_now,
    )


@app.post("/api/queue/next", dependencies=[Depends(require_host)])
async def api_queue_next() -> dict[str, Any]:
    return await state.next_song()


@app.post("/api/queue/{queue_id}/play", dependencies=[Depends(require_host)])
async def api_queue_play(queue_id: str) -> dict[str, Any]:
    return await state.play_queue_item(queue_id)


@app.post("/api/queue/{queue_id}/move", dependencies=[Depends(require_host)])
async def api_queue_move(queue_id: str, payload: MovePayload) -> dict[str, Any]:
    return await state.move_queue_item(queue_id, payload.direction)


@app.post("/api/queue/{queue_id}/reorder")
async def api_queue_reorder(
    queue_id: str, payload: ReorderPayload, request: Request
) -> dict[str, Any]:
    if is_host_authenticated(request):
        return await state.reorder_queue_item(queue_id, payload.new_index)

    if not payload.is_guest or not state.guest_requests_enabled:
        raise HTTPException(status_code=401, detail="ต้องเข้าสู่ระบบผู้ควบคุม (Host) ก่อน")

    req_name = (payload.requested_by or "").strip()
    target = next((q for q in state.queue if q["queue_id"] == queue_id), None)
    if not target:
        return state.snapshot()
    if not req_name or target.get("requested_by") != req_name:
        raise HTTPException(status_code=403, detail="สามารถย้ายได้เฉพาะเพลงที่คุณขอเองเท่านั้น")

    return await state.reorder_queue_item(queue_id, payload.new_index)


@app.delete("/api/queue/{queue_id}")
async def api_queue_remove(
    queue_id: str,
    request: Request,
    is_guest: bool = False,
    requested_by: str | None = Query(default=None, max_length=40),
) -> dict[str, Any]:
    if is_host_authenticated(request):
        return await state.remove_queue_item(queue_id)

    if not is_guest or not state.guest_requests_enabled:
        raise HTTPException(status_code=401, detail="ต้องเข้าสู่ระบบผู้ควบคุม (Host) ก่อน")

    req_name = (requested_by or "").strip()
    target = next((q for q in state.queue if q["queue_id"] == queue_id), None)
    if not target:
        return state.snapshot()
    if not req_name or target.get("requested_by") != req_name:
        raise HTTPException(status_code=403, detail="สามารถลบได้เฉพาะเพลงที่คุณขอเองเท่านั้น")

    return await state.remove_queue_item(queue_id)


@app.delete("/api/queue", dependencies=[Depends(require_host)])
async def api_queue_clear() -> dict[str, Any]:
    return await state.clear_queue()


@app.post("/api/song/current/karaoke", dependencies=[Depends(require_host)])
async def api_current_song_karaoke(
    payload: SongModePayload | None = None,
) -> dict[str, Any]:
    snap = await state.toggle_song_karaoke(
        None, payload.is_karaoke if payload else None
    )
    cur = snap.get("current_song")
    if cur and not cur.get("is_karaoke"):
        _queue_ai(cur["video_id"])
    return snap


@app.post("/api/queue/{queue_id}/karaoke", dependencies=[Depends(require_host)])
async def api_queue_song_karaoke(
    queue_id: str, payload: SongModePayload | None = None
) -> dict[str, Any]:
    snap = await state.toggle_song_karaoke(
        queue_id, payload.is_karaoke if payload else None
    )
    item = next((q for q in snap.get("queue", []) if q["queue_id"] == queue_id), None)
    if item and not item.get("is_karaoke"):
        _queue_ai(item["video_id"])
    return snap


@app.post("/api/playback", dependencies=[Depends(require_host)])
async def api_playback(payload: PlaybackPayload) -> dict[str, Any]:
    return await state.update_playback(
        is_playing=payload.is_playing,
        seek_to=payload.seek_to,
        volume=payload.volume,
    )


class EqProfilePayload(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    bands: list[float] | None = Field(default=None, min_length=5, max_length=5)


@app.post("/api/eq-profiles", dependencies=[Depends(require_host)])
async def api_save_eq_profile(payload: EqProfilePayload) -> dict[str, Any]:
    """Save the EQ (the bands given, or the one in use) under a name, and use it."""
    try:
        return await state.save_eq_profile(payload.name, payload.bands)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/eq-profiles/{profile_id}/apply", dependencies=[Depends(require_host)])
async def api_apply_eq_profile(profile_id: str) -> dict[str, Any]:
    try:
        return await state.apply_eq_profile(profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="ไม่พบโปรไฟล์นี้") from exc


@app.delete("/api/eq-profiles/{profile_id}", dependencies=[Depends(require_host)])
async def api_delete_eq_profile(profile_id: str) -> dict[str, Any]:
    try:
        return await state.delete_eq_profile(profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="ไม่พบโปรไฟล์นี้") from exc


@app.post("/api/audio-fx", dependencies=[Depends(require_host)])
async def api_audio_fx(payload: AudioFxPayload) -> dict[str, Any]:
    if (payload.vocal_cut is True or payload.guide_vocal is True) and state.current_song:
        _queue_ai(state.current_song["video_id"])
    return await state.update_audio_fx(
        vocal_cut=payload.vocal_cut,
        vocal_cut_strength=payload.vocal_cut_strength,
        guide_vocal=payload.guide_vocal,
        guide_vocal_level=payload.guide_vocal_level,
        pitch_semitones=payload.pitch_semitones,
        eq_preset=payload.eq_preset,
        eq_bands=payload.eq_bands,
        audio_enhance=payload.audio_enhance,
        loudness_match=payload.loudness_match,
        sfx_volume=payload.sfx_volume,
    )


@app.post("/api/lyrics", dependencies=[Depends(require_host)])
async def api_lyrics(payload: LyricsPayload) -> dict[str, Any]:
    return await state.update_lyrics(
        mode=payload.mode,
        lang=payload.lang,
        offset_ms=payload.offset_ms,
        lrc_id=payload.lrc_id,
        reset_lrc=payload.reset_lrc,
        duet_colors=payload.duet_colors,
        line_style=payload.line_style,
        look=payload.look,
        lead_ms=payload.lead_ms,
        font_scale=payload.font_scale,
        band_color=payload.band_color,
        band_opacity=payload.band_opacity,
    )


@app.post("/api/guest-settings", dependencies=[Depends(require_host)])
async def api_guest_settings(payload: GuestSettingsPayload) -> dict[str, Any]:
    return await state.set_guest_requests_enabled(payload.enabled)


@app.post("/api/guest-feedback-settings", dependencies=[Depends(require_host)])
async def api_guest_feedback_settings(payload: GuestSettingsPayload) -> dict[str, Any]:
    return await state.set_guest_feedback_enabled(payload.enabled)


# Reactions per address: a few a second is cheering; more is a finger held on the button
# (the Stage screen would fill with emoji).
_REACTION_BURST = 6
_REACTION_PER_S = 3.0
_reaction_buckets: dict[str, tuple[float, float]] = {}


def _reaction_allowed(addr: str) -> bool:
    now = time.monotonic()
    tokens, at = _reaction_buckets.get(addr, (float(_REACTION_BURST), now))
    tokens = min(float(_REACTION_BURST), tokens + (now - at) * _REACTION_PER_S)
    if tokens < 1:
        _reaction_buckets[addr] = (tokens, now)
        return False
    if len(_reaction_buckets) > 500:
        _reaction_buckets.clear()
    _reaction_buckets[addr] = (tokens - 1, now)
    return True


@app.post("/api/react")
async def api_react(payload: ReactionPayload, request: Request) -> dict[str, Any]:
    """A guest's reaction to the song on stage: it floats up the Stage screen."""
    if not _reaction_allowed(request.client.host if request.client else "?"):
        raise HTTPException(status_code=429, detail="ช้าลงหน่อย")
    try:
        return await state.add_reaction(payload.emoji, payload.name)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/vote")
async def api_vote(payload: VotePayload) -> dict[str, Any]:
    """A guest's stars (1-5) for the song on stage, in its last minute; one per device,
    changeable. Shown on the Stage screen near the song's end instead of the random score."""
    try:
        return await state.add_vote(payload.queue_id, payload.device, payload.stars, payload.name)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/auto-score-settings", dependencies=[Depends(require_host)])
async def api_auto_score_settings(payload: AutoScorePayload) -> dict[str, Any]:
    return await state.set_auto_score_enabled(payload.enabled)


@app.post("/api/video-quality", dependencies=[Depends(require_host)])
async def api_video_quality(payload: VideoQualityPayload) -> dict[str, Any]:
    """Picture quality for downloads: 720, 1080, 1440 (2K) or 2160 (4K). Songs in line
    already downloaded lower get a sharper picture in the background, unless the host
    turned that off (upgrades=false)."""
    if payload.height is not None:
        if payload.height not in VIDEO_HEIGHTS:
            raise HTTPException(status_code=400, detail=f"height must be one of {list(VIDEO_HEIGHTS)}")
        if payload.height != get_video_height():
            set_video_height(payload.height)
    if payload.upgrades is not None and payload.upgrades != get_picture_upgrades():
        set_picture_upgrades(payload.upgrades)
    if payload.playlist_prefetch is not None and payload.playlist_prefetch != get_playlist_prefetch():
        set_playlist_prefetch(payload.playlist_prefetch)
    if payload.sharpen is not None and payload.sharpen != get_picture_sharpen():
        set_picture_sharpen(payload.sharpen)
    snap = state.snapshot()
    await state.broadcast(snap)
    return snap


@app.post("/api/foreign-lyrics", dependencies=[Depends(require_host)])
async def api_foreign_lyrics(payload: ForeignLyricsPayload) -> dict[str, Any]:
    """Foreign songs: lyrics in English or in the song's own language. Open pages reload
    the lyrics of every song in the room."""
    if payload.mode != get_foreign_lyrics_mode():
        set_foreign_lyrics_mode(payload.mode)
        state.subtitle_status.clear()
        for vid in state.room_video_ids():
            await state.broadcast({"type": "ai_vocal_ready", "video_id": vid})
    snap = state.snapshot()
    await state.broadcast(snap)
    return snap


class StageFullscreenPayload(BaseModel):
    enter: bool


@app.post("/api/stage/fullscreen", dependencies=[Depends(require_host)])
async def api_stage_fullscreen(payload: StageFullscreenPayload) -> dict[str, Any]:
    """Every Stage screen goes full screen, or leaves it. A browser only lets a page go
    full screen after a tap on that screen, so the Stage asks for one tap anywhere."""
    await state.broadcast({"type": "stage_fullscreen", "enter": payload.enter})
    return state.snapshot()  # Control draws the answer as the room, like every other button


@app.post("/api/listen-loop", dependencies=[Depends(require_host)])
async def api_listen_loop(payload: ListenModePayload) -> dict[str, Any]:
    """Listen mode keeps every song in the queue: one that played goes back to the end,
    and none repeats before all the others have played."""
    return await state.set_listen_loop(payload.enabled)


@app.post("/api/listen-shuffle", dependencies=[Depends(require_host)])
async def api_listen_shuffle(payload: ListenModePayload) -> dict[str, Any]:
    """Listen mode plays the queue in a random order (on: the songs in line are mixed now,
    and each one added goes to a random place)."""
    return await state.set_listen_shuffle(payload.enabled)


@app.post("/api/listen-mode", dependencies=[Depends(require_host)])
async def api_listen_mode(payload: ListenModePayload) -> dict[str, Any]:
    return await state.set_listen_mode(payload.enabled)


async def _broadcast_playlists(playlists: list[dict[str, Any]]) -> None:
    _remember_playlists(playlists)
    await state.broadcast({"type": "playlists", "playlists": playlists})


@app.get("/api/system/ytdlp", dependencies=[Depends(require_host)])
async def api_ytdlp_status(refresh: bool = Query(default=False)) -> dict[str, Any]:
    """Installed yt-dlp vs the newest on PyPI (asked at most every 6 hours)."""
    return {**(await ytdlp_version.status(force=refresh)), "can_restart": app_update.can_restart()}


@app.post("/api/system/ytdlp/update", dependencies=[Depends(require_host)])
async def api_ytdlp_update() -> dict[str, Any]:
    """Install the newest yt-dlp; the server uses it after a restart."""
    return await ytdlp_version.update()


@app.get("/api/system/app-update", dependencies=[Depends(require_host)])
async def api_app_update_status(refresh: bool = Query(default=False)) -> dict[str, Any]:
    """This program vs GitHub (asked at most every 6 hours): new commits and what they say."""
    return await app_update.status(force=refresh)


@app.post("/api/system/app-update", dependencies=[Depends(require_host)])
async def api_app_update() -> dict[str, Any]:
    """Pull the newest version (and its libraries), then restart into it when this server
    can restart itself."""
    result = await app_update.update()
    if result.get("ok") and (result.get("pulled") or result.get("restart_needed")):
        result["restarting"] = app_update.restart_soon()
    result["boot"] = app_update.BOOT_ID
    return result


@app.post("/api/system/restart", dependencies=[Depends(require_host)])
async def api_system_restart() -> dict[str, Any]:
    """Restart the server (after an update to the program or yt-dlp). Pages reconnect."""
    if not app_update.restart_soon():
        raise HTTPException(status_code=409, detail="เซิร์ฟเวอร์นี้รีสตาร์ทตัวเองไม่ได้ ให้สั่ง karaoke ใหม่ใน Terminal")
    return {"restarting": True, "boot": app_update.BOOT_ID}


@app.get("/api/system/boot")
async def api_system_boot() -> dict[str, str]:
    """Which start of the server this is: a page waiting out a restart watches it change."""
    return {"boot": app_update.BOOT_ID}


class TlsRenewPayload(BaseModel):
    new_ca: bool = False


@app.get("/api/system/tls", dependencies=[Depends(require_host)])
async def api_tls_status() -> dict[str, Any]:
    """The Stage's HTTPS certificate and its CA: when they were made and when they end."""
    from app import tls

    st = tls.status()
    st["https_port"] = _https_port()
    st["mode"] = _https_mode
    st["modes"] = list(HTTPS_MODES)
    return st


class GuestPortPayload(BaseModel):
    port: int = Field(..., ge=0, le=65535)  # 0: no guest port


@app.get("/api/system/guest-port", dependencies=[Depends(require_host)])
async def api_guest_port() -> dict[str, Any]:
    return _guest_port_status()


@app.post("/api/system/guest-port", dependencies=[Depends(require_host)])
async def api_set_guest_port(payload: GuestPortPayload) -> dict[str, Any]:
    """The extra port for guests (e.g. 80, so the QR code has no :8000). Opened at the
    next start of karaoke; kept in .cache/settings.json."""
    main_ports = {int(os.environ.get("KARAOKE_PORT") or 8000), _https_port()}
    if payload.port and payload.port in main_ports:
        raise HTTPException(status_code=400, detail=f"พอร์ต {payload.port} เป็นพอร์ตของระบบอยู่แล้ว")
    yt_settings.save_setting("guest_port", payload.port)
    return _guest_port_status()


def _guest_port_status() -> dict[str, Any]:
    saved = yt_settings.read_settings().get("guest_port") or 0
    return {
        "saved": int(saved) if isinstance(saved, int) else 0,
        "open": guest_port(),
        "from_env": bool(os.environ.get("KARAOKE_GUEST_PORT_FIXED")),
        "join_url": _page_url("join"),
    }


class HttpsModePayload(BaseModel):
    mode: Literal["off", "stage", "host", "all"]


@app.post("/api/system/https-mode", dependencies=[Depends(require_host)])
async def api_https_mode(payload: HttpsModePayload) -> dict[str, Any]:
    """Which pages use HTTPS. Applies at once (links, QR codes, redirects); kept across
    restarts in .cache/settings.json."""
    global _https_mode
    _https_mode = payload.mode
    yt_settings.save_setting("https_mode", payload.mode)
    return {"mode": _https_mode, "https_port": _https_port()}


@app.post("/api/system/tls/renew", dependencies=[Depends(require_host)])
async def api_tls_renew(payload: TlsRenewPayload) -> dict[str, Any]:
    """Make the certificate again, for this machine's current address. Served from the
    next connection, no restart. new_ca also replaces the CA: Stage machines that
    installed the old one must install the new one."""
    from app import tls

    if not _https_port():
        raise HTTPException(status_code=409, detail="HTTPS ปิดอยู่")
    st = await asyncio.to_thread(tls.renew, payload.new_ca, [_get_lan_ip()])
    st["https_port"] = _https_port()
    st["mode"] = _https_mode
    st["modes"] = list(HTTPS_MODES)
    print(f"[TLS] new {'CA and ' if payload.new_ca else ''}server certificate", flush=True)
    return st


@app.get("/api/system/cache", dependencies=[Depends(require_host)])
async def api_cache_status() -> dict[str, Any]:
    """The song cache: its limit, what it uses, the disk's free space, and every song in it
    (title, size, picture height, when played) for Control > ตั้งค่า > ระบบ."""
    import shutil as _shutil

    from app import youtube_service as ys

    files = await asyncio.to_thread(ys.cached_song_files)
    limit_gb, limit_from = ys.cache_limit_gb()
    current = (state.current_song or {}).get("video_id")
    queued = set(state.room_video_ids())
    songs = []
    for vid, f in files.items():
        info = library.get(vid) or {}
        songs.append(
            {
                "video_id": vid,
                "title": info.get("title") or "",
                "channel": info.get("channel") or "",
                "duration_text": info.get("duration_text") or "",
                "thumbnail": info.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/default.jpg",
                "bytes": f["bytes"],
                "video_bytes": f["video_bytes"],
                "has_video": f["has_video"],
                "has_ai": f["has_ai"],
                "height": f["height"],
                "last_played": info.get("last_played") or 0,
                "plays": int(info.get("plays") or 0),
                "used": f["used"],
                "playing": vid == current,
                "queued": vid in queued and vid != current,
                "in_playlist": vid in _playlist_songs,
            }
        )
    songs.sort(key=lambda x: x["bytes"], reverse=True)
    try:
        disk = _shutil.disk_usage(ys.CACHE_DIR)
        free, disk_total = disk.free, disk.total
    except OSError:
        free = disk_total = 0
    return {
        "limit_gb": limit_gb,
        "limit_from": limit_from,
        "min_gb": ys.CACHE_GB_MIN,
        "max_gb": ys.CACHE_GB_MAX,
        "used_bytes": sum(x["bytes"] for x in songs),
        "disk_free_bytes": free,
        "disk_total_bytes": disk_total,
        "songs": songs,
    }


class CacheLimitPayload(BaseModel):
    gb: float = Field(..., ge=1, le=4000)


# --- Backup: a copy of .cache/ on another drive, to move to a new machine ---------------

_BACKUP_AUTO_EVERY_S = 24 * 3600
_BACKUP_CHECK_EVERY_S = 15 * 60


class BackupSettingsPayload(BaseModel):
    place: str = Field("", max_length=500)
    auto: bool = False


def _backup_settings() -> dict[str, Any]:
    st = yt_settings.read_settings()
    last = st.get("backup_last")
    return {
        "place": str(st.get("backup_place") or ""),
        "auto": st.get("backup_auto") is True,
        "last": last if isinstance(last, dict) else None,
    }


def _run_backup(place: str, why: str) -> dict[str, Any]:
    """One backup (in a worker thread); its result is kept in settings for Control."""
    try:
        result = backup_service.backup(yt_settings.CACHE_DIR, place)
        last = {"ok": True, "at": int(time.time()), "why": why, "place": result["place"],
                "copied": result["copied"], "failed": result["failed"],
                "files": result["files"], "bytes": result["bytes"]}
        print(f"[Backup] {why}: copied {result['copied']} file(s) to {result['place']}", flush=True)
    except backup_service.BackupError as exc:
        last = {"ok": False, "at": int(time.time()), "why": why, "error": str(exc)}
        print(f"[Backup] {why} failed: {exc}", flush=True)
    yt_settings.save_setting("backup_last", last)
    return last


@app.get("/api/backup", dependencies=[Depends(require_host)])
async def api_backup_status() -> dict[str, Any]:
    """Where backups go, the last one, the one running now, and drives to pick from."""
    return {
        **_backup_settings(),
        "progress": backup_service.progress.as_dict(),
        "places": await asyncio.to_thread(backup_service.places),
    }


@app.post("/api/backup/settings", dependencies=[Depends(require_host)])
async def api_backup_settings(payload: BackupSettingsPayload) -> dict[str, Any]:
    place = payload.place.strip()
    if place:
        try:
            await asyncio.to_thread(backup_service.check_backup_place, place)
        except backup_service.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    yt_settings.save_setting("backup_place", place)
    yt_settings.save_setting("backup_auto", bool(payload.auto and place))
    return _backup_settings()


@app.post("/api/backup/run", dependencies=[Depends(require_host)])
async def api_backup_run() -> dict[str, Any]:
    """Start a backup now; Control follows it through GET /api/backup."""
    place = _backup_settings()["place"]
    if not place:
        raise HTTPException(status_code=400, detail="ยังไม่ได้เลือกที่เก็บสำรอง")
    if backup_service.progress.running:
        raise HTTPException(status_code=409, detail="กำลังสำรองอยู่แล้ว")
    try:
        await asyncio.to_thread(backup_service.check_backup_place, place)
    except backup_service.BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    asyncio.get_running_loop().run_in_executor(None, _run_backup, place, "กดสำรอง")
    await asyncio.sleep(0.05)
    return {"progress": backup_service.progress.as_dict()}


@app.get("/api/backup/data.zip", dependencies=[Depends(require_host)])
async def api_backup_data_zip() -> Response:
    """Library, playlists, settings and lyrics in one small zip (no videos)."""
    data = await asyncio.to_thread(backup_service.data_zip_bytes, yt_settings.CACHE_DIR)
    stamp = time.strftime("%Y%m%d")
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="karaoke-data-{stamp}.zip"'},
    )


async def _backup_on_schedule() -> None:
    """With automatic backup on: once a day, when the backup drive is there."""
    while True:
        await asyncio.sleep(_BACKUP_CHECK_EVERY_S)
        try:
            st = _backup_settings()
            last = st["last"] or {}
            due = time.time() - float(last.get("at") or 0) >= _BACKUP_AUTO_EVERY_S or not last.get("ok")
            if st["auto"] and st["place"] and due and not backup_service.progress.running:
                if Path(st["place"]).is_dir():  # drive plugged in
                    await asyncio.to_thread(_run_backup, st["place"], "สำรองอัตโนมัติ")
        except Exception as exc:
            print(f"[Backup] automatic backup check failed: {exc}", flush=True)


@app.post("/api/system/cache/limit", dependencies=[Depends(require_host)])
async def api_cache_limit(payload: CacheLimitPayload) -> dict[str, Any]:
    """Set how much disk the song cache may use; a smaller limit frees space now
    (songs playing, queued or in a playlist are kept)."""
    from app import youtube_service as ys

    removed = await asyncio.to_thread(ys.set_cache_limit_gb, payload.gb)
    print(f"[Cache] limit set to {payload.gb:g} GB; removed {len(removed)} song(s)", flush=True)
    return {"limit_gb": ys.cache_limit_gb()[0], "removed": removed}


@app.delete("/api/system/cache/{video_id}", dependencies=[Depends(require_host)])
async def api_cache_delete(video_id: str) -> dict[str, Any]:
    """Delete one song's files (video, separated vocals, lyric timing). Not the song
    playing now. It stays in history and downloads again if played."""
    from app import youtube_service as ys

    try:
        ys.validate_video_id(video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if (state.current_song or {}).get("video_id") == video_id:
        raise HTTPException(status_code=409, detail="เพลงนี้กำลังเล่นอยู่")
    freed = await asyncio.to_thread(ys.delete_cached_song, video_id)
    print(f"[Cache] deleted {video_id} ({freed / 1024**2:.0f} MB)", flush=True)
    return {"freed_bytes": freed}


@app.get("/api/library", dependencies=[Depends(require_host)])
async def api_library() -> dict[str, Any]:
    """Songs played before that are still downloaded: they start at once."""
    return {"songs": library.cached_songs(is_media_cached)}


@app.get("/api/playlists", dependencies=[Depends(require_host)])
async def api_list_playlists() -> dict[str, Any]:
    return {"playlists": await playlist_service.list_playlists()}


@app.post("/api/playlists", dependencies=[Depends(require_host)])
async def api_create_playlist(payload: PlaylistCreatePayload) -> dict[str, Any]:
    songs: list[dict[str, Any]] | None = None
    if payload.from_queue:
        songs = []
        if state.current_song:
            songs.append(state.current_song)
        songs.extend(state.queue)
    try:
        playlist, playlists = await playlist_service.create_playlist(payload.name, songs=songs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _broadcast_playlists(playlists)
    return {"playlist": playlist, "playlists": playlists}


@app.patch("/api/playlists/{playlist_id}", dependencies=[Depends(require_host)])
async def api_rename_playlist(
    playlist_id: str, payload: PlaylistRenamePayload
) -> dict[str, Any]:
    try:
        playlists = await playlist_service.rename_playlist(playlist_id, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if playlists is None:
        raise HTTPException(status_code=404, detail="ไม่พบเพลย์ลิสต์")
    await _broadcast_playlists(playlists)
    return {"playlists": playlists}


@app.delete("/api/playlists/{playlist_id}", dependencies=[Depends(require_host)])
async def api_delete_playlist(playlist_id: str) -> dict[str, Any]:
    deleted, playlists = await playlist_service.delete_playlist(playlist_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="ไม่พบเพลย์ลิสต์")
    await _broadcast_playlists(playlists)
    return {"playlists": playlists}


@app.post("/api/playlists/{playlist_id}/songs", dependencies=[Depends(require_host)])
async def api_playlist_add_song(
    playlist_id: str, payload: PlaylistSongPayload
) -> dict[str, Any]:
    try:
        validate_video_id(payload.video_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    playlist, added, playlists = await playlist_service.add_song(
        playlist_id, payload.model_dump()
    )
    if playlist is None:
        raise HTTPException(status_code=404, detail="ไม่พบเพลย์ลิสต์")
    await _broadcast_playlists(playlists)
    return {"playlist": playlist, "added": added, "playlists": playlists}


@app.delete(
    "/api/playlists/{playlist_id}/songs/{item_id}",
    dependencies=[Depends(require_host)],
)
async def api_playlist_remove_song(playlist_id: str, item_id: str) -> dict[str, Any]:
    playlist, playlists = await playlist_service.remove_song(playlist_id, item_id)
    if playlist is None:
        raise HTTPException(status_code=404, detail="ไม่พบเพลย์ลิสต์")
    await _broadcast_playlists(playlists)
    return {"playlist": playlist, "playlists": playlists}


@app.post("/api/playlists/{playlist_id}/play", dependencies=[Depends(require_host)])
async def api_playlist_play(
    playlist_id: str, payload: PlaylistPlayPayload | None = None
) -> dict[str, Any]:
    playlist = await playlist_service.get_playlist(playlist_id)
    if playlist is None:
        raise HTTPException(status_code=404, detail="ไม่พบเพลย์ลิสต์")
    songs = [dict(s) for s in playlist.get("songs", [])]
    if not songs:
        raise HTTPException(status_code=400, detail="เพลย์ลิสต์นี้ยังไม่มีเพลง")

    opts = payload or PlaylistPlayPayload()
    if opts.shuffle and len(songs) > 1:
        random.SystemRandom().shuffle(songs)

    for s in songs[:2]:
        prefetch_media(s["video_id"])

    return await state.load_playlist_songs(
        songs,
        replace=(opts.mode == "replace"),
        listen_mode=opts.listen_mode,
    )


@app.post("/api/sfx", dependencies=[Depends(require_host)])
async def api_sfx(payload: SfxPayload) -> dict[str, Any]:
    return await state.trigger_sfx(payload.effect)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await state.connect(ws)
    is_host = not on_guest_port(ws) and (  # type: ignore[arg-type]
        verify_session_token(ws.cookies.get(SESSION_COOKIE_NAME))
        or verify_remember_token(ws.cookies.get(REMEMBER_COOKIE_NAME))
    )
    try:
        while True:
            msg = await ws.receive_json()
            msg_type = msg.get("type")
            if msg_type == "register_stage":
                await state.register_stage(ws)
            elif msg_type == "progress":
                await state.report_progress(
                    position=float(msg.get("position", 0.0)),
                    duration=float(msg.get("duration", 0.0)) if msg.get("duration") else None,
                    sender=ws,
                )
            elif msg_type == "stage_screen":
                await state.set_stage_fullscreen(
                    ws, bool(msg.get("fullscreen")), waiting_tap=bool(msg.get("waiting_tap"))
                )
            elif msg_type == "ended":
                if state._master_stage is None or state._master_stage is ws:
                    await state.next_song()
            elif msg_type == "auto_score":
                if state._master_stage is None or state._master_stage is ws:
                    await state.trigger_auto_score(msg.get("queue_id"))
            elif msg_type == "playback" and is_host:
                await state.update_playback(
                    is_playing=msg.get("is_playing"),
                    seek_to=msg.get("seek_to"),
                    volume=msg.get("volume"),
                )
    except WebSocketDisconnect:
        await state.disconnect_async(ws)
    except Exception:
        await state.disconnect_async(ws)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
