"""
Lightweight aiohttp web API server.
Runs inside the same asyncio event loop as the bot.

Endpoints:
  GET  /health          -> 200 OK
  POST /api/qr-login    -> accept a QR login token on behalf of a stored session
"""

import base64
import json
import logging

from aiohttp import web

from config import ALLOWED_ORIGIN
from session_manager import consume_view_token, get_session_by_phone, build_client


def _cors_headers(origin: str | None) -> dict:
    """Return CORS headers. Only allow the configured GitHub Pages origin."""
    allowed = ALLOWED_ORIGIN or "*"
    actual  = origin or ""
    if allowed == "*" or actual == allowed:
        allow = actual or allowed
    else:
        allow = allowed
    return {
        "Access-Control-Allow-Origin":  allow,
        "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }


async def health_handler(request: web.Request) -> web.Response:
    return web.Response(
        text=json.dumps({"status": "ok"}),
        content_type="application/json",
        headers=_cors_headers(request.headers.get("Origin")),
    )


async def qr_login_handler(request: web.Request) -> web.Response:
    """
    POST /api/qr-login
    Body JSON: { "view_token": "...", "qr_token": "..." }

    view_token  - single-use 60-second token created by create_view_token()
    qr_token    - base64url token extracted from tg://login?token=<qr_token>

    Response on success:
      { "status": "ok", "has_2fa": false }
      { "status": "ok", "has_2fa": true, "two_fa": "<password>" }
    Response on error:
      { "status": "error", "message": "..." }
    """
    origin = request.headers.get("Origin")
    cors   = _cors_headers(origin)

    # Pre-flight
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=cors)

    try:
        body = await request.json()
    except Exception:
        return web.Response(
            text=json.dumps({"status": "error", "message": "Invalid JSON body"}),
            status=400, content_type="application/json", headers=cors,
        )

    view_token = (body.get("view_token") or "").strip()
    qr_token   = (body.get("qr_token")   or "").strip()

    if not view_token or not qr_token:
        return web.Response(
            text=json.dumps({"status": "error", "message": "Missing view_token or qr_token"}),
            status=400, content_type="application/json", headers=cors,
        )

    # Consume and validate the view token (single-use, 60s TTL)
    token_data = consume_view_token(view_token)
    if token_data is None:
        return web.Response(
            text=json.dumps({"status": "error", "message": "Invalid or expired view_token"}),
            status=403, content_type="application/json", headers=cors,
        )

    phone = token_data["phone"]

    # Fetch the session record
    sdata = await get_session_by_phone(phone)
    if sdata is None:
        return web.Response(
            text=json.dumps({"status": "error", "message": "Session not found"}),
            status=404, content_type="application/json", headers=cors,
        )

    client_type = sdata.get("client_type", "telethon")

    # Decode the QR token (base64url, may need padding)
    try:
        padded    = qr_token + "=" * (-len(qr_token) % 4)
        raw_token = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        return web.Response(
            text=json.dumps({"status": "error", "message": f"Bad qr_token encoding: {exc}"}),
            status=400, content_type="application/json", headers=cors,
        )

    # Accept the login token using the stored session
    client = None
    try:
        client = await build_client(sdata)

        if client_type == "pyrogram":
            from pyrogram.raw.functions.auth import AcceptLoginToken
            await client.start()
            await client.invoke(AcceptLoginToken(token=raw_token))

        else:  # telethon
            from telethon.tl.functions.auth import AcceptLoginTokenRequest
            await client.connect()
            await client(AcceptLoginTokenRequest(token=raw_token))

    except Exception as exc:
        logging.exception("QR login AcceptLoginToken failed for %s", phone)
        return web.Response(
            text=json.dumps({"status": "error", "message": str(exc)}),
            status=500, content_type="application/json", headers=cors,
        )
    finally:
        if client is not None:
            try:
                if client_type == "pyrogram":
                    await client.stop()
                else:
                    await client.disconnect()
            except Exception:
                pass

    # Check whether a 2FA password is stored
    two_fa = sdata.get("two_fa") or None
    if two_fa:
        payload = {"status": "ok", "has_2fa": True, "two_fa": two_fa}
    else:
        payload = {"status": "ok", "has_2fa": False}

    return web.Response(
        text=json.dumps(payload),
        content_type="application/json",
        headers=cors,
    )


def build_web_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/health",        health_handler)
    app.router.add_post("/api/qr-login", qr_login_handler)
    app.router.add_route("OPTIONS", "/api/qr-login", qr_login_handler)
    return app
