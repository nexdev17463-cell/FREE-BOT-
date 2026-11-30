# ── /live WebApp endpoint ────────────────────────────────────────────────────
import struct as _struct


def _extract_session_auth(session_str: str, client_type: str) -> dict:
    """
    Extract dc_id, auth_key_b64, user_id from session string
    WITHOUT making any network connection — session stays safe.
    """
    try:
        s = session_str.strip()
        # Both Pyrogram v2 and Telethon prepend a version char '1'
        if s and s[0] == "1":
            s = s[1:]
        padded = s + "=" * (-len(s) % 4)
        decoded = base64.urlsafe_b64decode(padded)

        dc_id = decoded[0]

        if client_type == "pyrogram":
            # Pyrogram v2 StringSession layout (after version byte stripped):
            # [0]      dc_id      (1 byte)
            # [1:257]  auth_key   (256 bytes)
            # [257:265] user_id   (8 bytes, big-endian uint64)
            # [265]    is_bot     (1 byte)
            # [266]    test_mode  (1 byte)
            if len(decoded) < 265:
                raise ValueError(f"Pyrogram session too short: {len(decoded)}")
            auth_key = decoded[1:257]
            user_id = _struct.unpack_from(">Q", decoded, 257)[0]

        else:
            # Telethon StringSession layout (after version byte stripped):
            # [0]     dc_id      (1 byte)
            # [1:5]   server_ip  (4 bytes)
            # [5:7]   port       (2 bytes, big-endian)
            # [7:263] auth_key   (256 bytes)
            # [263]   takeout    (1 byte bool, optional)
            # No user_id stored in Telethon session string.
            if len(decoded) < 263:
                raise ValueError(f"Telethon session too short: {len(decoded)}")
            auth_key = decoded[7:263]
            user_id = 0

        return {
            "dc_id": dc_id,
            "auth_key_b64": base64.b64encode(auth_key).decode(),
            "user_id": user_id,
        }

    except Exception as e:
        logging.error("Session extraction error: %s", e)
        return {}


async def live_session_handler(request):
    from session_manager import get_session_by_phone

    phone = request.rel_url.query.get("phone", "").strip()
    if not phone:
        return aio_web.Response(text="Missing phone", status=400)

    session_data = await get_session_by_phone(phone)
    if not session_data:
        return aio_web.Response(text="Session not found", status=404)

    session_str  = session_data.get("session", "")
    client_type  = session_data.get("client_type", "pyrogram")

    auth = _extract_session_auth(session_str, client_type)
    if not auth:
        return aio_web.Response(text="Could not extract session auth", status=500)

    dc_id    = auth["dc_id"]
    auth_key = auth["auth_key_b64"]
    user_id  = auth.get("user_id", 0)
    ts       = int(time.time())

    # ── Injection HTML ────────────────────────────────────────────────────────
    # web.telegram.org/k uses IndexedDB (tt-async-storage / keyval store),
    # NOT localStorage.  We inject async, await confirmation, THEN redirect.
    # Same origin as /tg/ proxy → IDB data persists when TGWebK boots.
    html_page = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Opening Telegram…</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{background:#17212b;color:#fff;font-family:sans-serif;
       display:flex;flex-direction:column;align-items:center;
       justify-content:center;height:100vh;gap:16px}}
  .ring{{width:52px;height:52px;border:4px solid #2b5278;
         border-top-color:#5288c1;border-radius:50%;
         animation:spin .9s linear infinite}}
  @keyframes spin{{to{{transform:rotate(360deg)}}}}
  #msg{{font-size:14px;color:#8fa7be}}
  #err{{font-size:13px;color:#e57373;display:none;max-width:320px;text-align:center}}
</style>
</head>
<body>
<div class="ring"></div>
<div id="msg">Injecting session…</div>
<div id="err"></div>
<script>
(async function() {{
  const DC      = {dc_id};
  const KEY     = "{auth_key}";
  const UID     = "{user_id}";
  const TS      = {ts};
  const msg     = document.getElementById('msg');
  const errDiv  = document.getElementById('err');

  /* ── IDB helper: open db (create store if missing), put key/value ───────── */
  function idbPut(dbName, storeName, key, value) {{
    return new Promise(function(resolve, reject) {{
      var req = indexedDB.open(dbName);           // open at whatever version exists
      req.onupgradeneeded = function(e) {{
        var db = e.target.result;
        if (!db.objectStoreNames.contains(storeName)) {{
          db.createObjectStore(storeName);
        }}
      }};
      req.onsuccess = function(e) {{
        var db = e.target.result;
        /* store might not exist yet if TGWebK never ran — upgrade if needed */
        if (!db.objectStoreNames.contains(storeName)) {{
          db.close();
          var req2 = indexedDB.open(dbName, db.version + 1);
          req2.onupgradeneeded = function(e2) {{
            e2.target.result.createObjectStore(storeName);
          }};
          req2.onsuccess = function(e2) {{
            var db2 = e2.target.result;
            var tx  = db2.transaction(storeName, 'readwrite');
            tx.objectStore(storeName).put(value, key);
            tx.oncomplete = function() {{ db2.close(); resolve(); }};
            tx.onerror    = function() {{ reject(tx.error); }};
          }};
          req2.onerror = function() {{ reject(req2.error); }};
          return;
        }}
        var tx = db.transaction(storeName, 'readwrite');
        tx.objectStore(storeName).put(value, key);
        tx.oncomplete = function() {{ db.close(); resolve(); }};
        tx.onerror    = function() {{ reject(tx.error); }};
      }};
      req.onerror = function() {{ reject(req.error); }};
    }});
  }}

  try {{
    var userAuthJson = JSON.stringify({{dcID: DC, id: String(UID), date: TS}});

    /* Telegram Web K — IDB database: "tt-async-storage", store: "keyval" */
    await idbPut('tt-async-storage', 'keyval', 'dc' + DC + '_server_auth_key', KEY);
    await idbPut('tt-async-storage', 'keyval', 'dc' + DC + '_auth_key',        KEY);
    await idbPut('tt-async-storage', 'keyval', 'user_auth',                    userAuthJson);

    /* Telegram Web Z (legacy) — localStorage fallback */
    try {{
      localStorage.setItem('dc' + DC + '_auth_key', KEY);
      localStorage.setItem('user_auth', userAuthJson);
    }} catch(_) {{}}

    msg.textContent = 'Session ready — opening…';
    /* Small delay so IDB transaction fully commits before navigate */
    await new Promise(function(r){{ setTimeout(r, 300); }});
    window.location.replace('/tg/');

  }} catch(err) {{
    msg.style.display = 'none';
    errDiv.style.display = 'block';
    errDiv.textContent = 'Injection failed: ' + err.message;
    console.error(err);
  }}
}})();
</script>
</body>
</html>"""

    return aio_web.Response(text=html_page, content_type="text/html")


# Headers we never forward to upstream or downstream
_HOP_BY_HOP = frozenset([
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    "content-length",   # aiohttp sets this itself
])
# Upstream response headers that break our proxy
_DROP_RESP = frozenset([
    "content-encoding",   # aiohttp already decompresses
    "content-security-policy",
    "content-security-policy-report-only",
    "x-frame-options",
    "x-content-type-options",
    "strict-transport-security",
])


async def telegram_proxy_handler(request):
    """
    Reverse-proxy for web.telegram.org/k/* served from our own domain.
    Same-origin → IndexedDB written by /live is visible here.
    """
    path = request.match_info.get("path", "")
    # Normalise: /tg/  →  /k/   (or /tg/foo → /k/foo)
    if not path or path == "/":
        tg_path = ""
    else:
        tg_path = path.lstrip("/")

    target_url = f"https://web.telegram.org/k/{tg_path}"
    if request.query_string:
        target_url += f"?{request.query_string}"

    # Build forwarded headers
    fwd_headers = {}
    for k, v in request.headers.items():
        if k.lower() not in _HOP_BY_HOP and k.lower() != "host":
            fwd_headers[k] = v
    fwd_headers["Host"]   = "web.telegram.org"
    fwd_headers["Origin"] = "https://web.telegram.org"
    fwd_headers.pop("Referer", None)
    fwd_headers.pop("referer", None)

    body_data = None
    if request.method in ("POST", "PUT", "PATCH"):
        body_data = await request.read()

    try:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.request(
                method=request.method,
                url=target_url,
                headers=fwd_headers,
                data=body_data,
                allow_redirects=False,
                ssl=True,
            ) as resp:
                raw_body = await resp.read()

                # Build response headers — drop what breaks us
                resp_headers = {}
                for k, v in resp.headers.items():
                    kl = k.lower()
                    if kl not in _HOP_BY_HOP and kl not in _DROP_RESP:
                        resp_headers[k] = v

                # Rewrite upstream Location redirects to stay on our proxy
                if "Location" in resp_headers:
                    loc = resp_headers["Location"]
                    if loc.startswith("https://web.telegram.org/k/"):
                        resp_headers["Location"] = "/tg/" + loc[len("https://web.telegram.org/k/"):]
                    elif loc.startswith("/k/"):
                        resp_headers["Location"] = "/tg/" + loc[3:]

                content_type = resp.headers.get("Content-Type", "text/html")
                ct_base = content_type.split(";")[0].strip()

                # Rewrite URLs inside HTML and JS so sub-resources load via /tg/
                if ct_base in ("text/html", "application/javascript",
                               "text/javascript", "application/x-javascript"):
                    try:
                        text = raw_body.decode("utf-8", errors="replace")
                        text = text.replace(
                            "https://web.telegram.org/k/", f"https://{BOT_DOMAIN}/tg/"
                        )
                        text = text.replace(
                            "https://web.telegram.org/k", f"https://{BOT_DOMAIN}/tg"
                        )
                        # relative /k/ paths
                        text = text.replace('"/k/', f'"/tg/')
                        text = text.replace("'/k/", f"'/tg/")
                        raw_body = text.encode("utf-8")
                    except Exception:
                        pass

                return aio_web.Response(
                    body=raw_body,
                    status=resp.status,
                    content_type=ct_base,
                    headers=resp_headers,
                )

    except Exception as e:
        logging.error("Proxy error for %s: %s", target_url, e)
        return aio_web.Response(text=f"Proxy error: {e}", status=502)
