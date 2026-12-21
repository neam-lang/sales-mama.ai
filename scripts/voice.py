"""Twilio and Inworld clients for phone_check.py, call.py and connect.py (ADR-0011).

Standard library only. Secrets live OUTSIDE the repo (channels.config_dir(), mode 600):

    ~/.config/sales-mama/twilio.json    account_sid, api_key_sid, api_key_secret (typed by a person)
    ~/.config/sales-mama/inworld.json   api_key (the Base64 key from the Inworld portal)

With env MAMA_VOICE_TRANSPORT=fake nothing leaves the machine: Lookup, calls, Sync, Functions and Inworld
return deterministic fakes (selftest.py). The fake call store lives in the config folder.

Import only; set up with `python3 scripts/connect.py twilio` and `... inworld`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import channels as ch  # noqa: E402

API = "https://api.twilio.com/2010-04-01"
LOOKUP = "https://lookups.twilio.com/v2/PhoneNumbers"
SYNC = "https://sync.twilio.com/v1"
SERVERLESS = "https://serverless.twilio.com/v1"
UPLOAD = "https://serverless-upload.twilio.com/v1"
INWORLD_TTS = "https://api.inworld.ai/tts/v1/voice"
TIMEOUT = 30
VoiceError = ch.ChannelError

# Deterministic fake outcomes by the number's last digit (selftest): status, answered_by, outcome
FAKE = {"0": ("no-answer", "", ""), "1": ("completed", "human", "interested"),
        "2": ("completed", "human", "callback"), "3": ("completed", "human", "wrong_person"),
        "4": ("completed", "machine_start", "machine"), "5": ("busy", "", ""),
        "6": ("completed", "human", "no_response"), "7": ("failed", "", ""),
        "8": ("completed", "unknown", "interested"), "9": ("completed", "human", "stop")}


def fake() -> bool:
    return os.environ.get("MAMA_VOICE_TRANSPORT", "").strip().lower() == "fake"


# ----------------------------------------------------------------------------
# Credentials
# ----------------------------------------------------------------------------
def twilio_creds() -> dict:
    if fake():
        return {"account_sid": "AC" + "0" * 32, "api_key_sid": "SK" + "0" * 32, "api_key_secret": "fake"}
    c = ch.read_secret("twilio.json")
    if not (c.get("account_sid") and c.get("api_key_sid") and c.get("api_key_secret")):
        raise VoiceError("Twilio is not connected: ask a person to run `! python3 scripts/connect.py twilio`")
    return c


def inworld_key() -> str:
    if fake():
        return "fake"
    k = ch.read_secret("inworld.json").get("api_key", "")
    if not k:
        raise VoiceError("Inworld is not connected: ask a person to run `! python3 scripts/connect.py inworld`")
    return k


def twilio_status() -> dict:
    if fake():
        return {"ok": True, "detail": "fake transport", "account": "AC…0000"}
    c = ch.read_secret("twilio.json")
    ok = bool(c.get("account_sid") and c.get("api_key_sid") and c.get("api_key_secret"))
    return {"ok": ok, "detail": f"connected {c.get('connected', '')}" if ok else "not connected",
            "account": (c.get("account_sid", "")[:6] + "…" + c.get("account_sid", "")[-4:]) if ok else ""}


def inworld_status() -> dict:
    if fake():
        return {"ok": True, "detail": "fake transport"}
    c = ch.read_secret("inworld.json")
    return {"ok": bool(c.get("api_key")), "detail": f"connected {c.get('connected', '')}" if c.get("api_key")
            else "not connected"}


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
def _multipart(fields: dict, file_field: str, filename: str, content: bytes, ctype: str) -> tuple[bytes, str]:
    boundary = "----mama" + uuid.uuid4().hex
    out = b""
    for k, v in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"


def _http(method: str, url: str, *, auth: str, form: list | dict | None = None, data: dict | None = None,
          raw: tuple[bytes, str] | None = None, retries: int = 3) -> dict:
    headers = {"Accept": "application/json", "Authorization": auth}
    body = None
    if raw is not None:
        body, headers["Content-Type"] = raw
    elif form is not None:
        body = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                text = resp.read().decode("utf-8") or "{}"
                return json.loads(text) if text.strip().startswith(("{", "[")) else {"raw": text}
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            try:
                detail = json.loads(exc.read().decode("utf-8"))
            except Exception:  # noqa: BLE001
                detail = {}
            msg = detail.get("message") or detail.get("error") or exc.reason
            code = detail.get("code")
            raise VoiceError(f"HTTP {exc.code}{f' (Twilio {code})' if code else ''}: {msg}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            raise VoiceError(f"network error: {exc}") from None
    raise VoiceError("unreachable")


def _tauth(c: dict) -> str:
    return "Basic " + base64.b64encode(f"{c['api_key_sid']}:{c['api_key_secret']}".encode()).decode()


def _tw(method: str, url: str, **kw) -> dict:
    return _http(method, url, auth=_tauth(twilio_creds()), **kw)


def _pages(url: str, key: str) -> Iterator[dict]:
    while url:
        page = _tw("GET", url)
        yield from page.get(key) or []
        nxt = page.get("next_page_uri") or (page.get("meta") or {}).get("next_page_url")
        url = (("https://api.twilio.com" + nxt) if nxt and nxt.startswith("/") else nxt) or ""


# ----------------------------------------------------------------------------
# Lookup v2
# ----------------------------------------------------------------------------
def lookup(e164: str, line_type: bool = False) -> dict:
    """{valid, errors, country, national, line_type, carrier}."""
    if fake():
        d = e164[-1:] or "0"
        lt = {"0": "landline", "7": "fixedVoip"}.get(d, "mobile")
        return {"valid": d != "7", "errors": [] if d != "7" else ["INVALID_BUT_POSSIBLE"], "country": "",
                "national": e164, "line_type": lt if line_type else "", "carrier": "FakeTel" if line_type else ""}
    q = "?Fields=line_type_intelligence" if line_type else ""
    r = _tw("GET", f"{LOOKUP}/{urllib.parse.quote(e164)}{q}")
    lti = r.get("line_type_intelligence") or {}
    return {"valid": bool(r.get("valid")), "errors": r.get("validation_errors") or [],
            "country": r.get("country_code") or "", "national": r.get("national_format") or "",
            "line_type": lti.get("type") or "", "carrier": lti.get("carrier_name") or ""}


# ----------------------------------------------------------------------------
# Calls
# ----------------------------------------------------------------------------
def _fake_store() -> Path:
    return ch.config_dir() / "fake_calls.json"


def _fake_load() -> dict:
    p = _fake_store()
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def _fake_save(d: dict) -> None:
    p = _fake_store()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1), encoding="utf-8")


def create_call(*, to: str, from_: str, url: str = "", twiml: str = "", ring_timeout: int, amd_timeout: int,
                amd: bool = True) -> str:
    """Place one call (the flow at `url`, or inline `twiml`); Twilio queues it at the account's CPS. Returns the SID."""
    if fake():
        store = _fake_load()
        sid = "CA" + hashlib.sha1(f"{to}{time.time_ns()}".encode()).hexdigest()[:32]
        store[sid] = {"to": to, "from": from_, "url": url}
        _fake_save(store)
        return sid
    c = twilio_creds()
    form = {"To": to, "From": from_, "Timeout": str(ring_timeout), "Record": "false"}
    if amd:
        form.update({"MachineDetection": "Enable", "MachineDetectionTimeout": str(max(3, amd_timeout))})
    form.update({"Twiml": twiml} if twiml else {"Url": url, "Method": "POST"})
    r = _tw("POST", f"{API}/Accounts/{c['account_sid']}/Calls.json", form=form)
    return r.get("sid", "")


def get_call(sid: str) -> dict:
    if fake():
        v = _fake_load().get(sid) or {"to": "+0"}
        st, ab, _ = FAKE[v["to"][-1]]
        return {"sid": sid, "status": st, "answered_by": ab, "duration": "3" if st == "completed" else "0"}
    c = twilio_creds()
    x = _tw("GET", f"{API}/Accounts/{c['account_sid']}/Calls/{sid}.json")
    return {"sid": sid, "status": x.get("status"), "answered_by": x.get("answered_by") or "",
            "duration": x.get("duration") or "0", "price": x.get("price"), "price_unit": x.get("price_unit")}


def calls_since(day: str, from_: str) -> Iterator[dict]:
    """Calls placed from our number since `day` (YYYY-MM-DD): sid, to, status, answered_by, duration."""
    if fake():
        for sid, v in _fake_load().items():
            st, ab, _ = FAKE[v["to"][-1]]
            yield {"sid": sid, "to": v["to"], "status": st, "answered_by": ab,
                   "duration": "35" if st == "completed" else "0", "start_time": day}
        return
    c = twilio_creds()
    q = urllib.parse.urlencode({"From": from_, "StartTime>": day, "PageSize": 1000})
    for x in _pages(f"{API}/Accounts/{c['account_sid']}/Calls.json?{q}", "calls"):
        yield {"sid": x.get("sid"), "to": x.get("to"), "status": x.get("status"),
               "answered_by": x.get("answered_by") or "", "duration": x.get("duration") or "0",
               "start_time": x.get("start_time") or ""}


# ----------------------------------------------------------------------------
# Sync (call outcomes written by the Twilio Function)
# ----------------------------------------------------------------------------
def ensure_sync(name: str = "sales-mama-voice", map_name: str = "call-outcomes") -> tuple[str, str]:
    if fake():
        return "IS" + "0" * 32, "MP" + "0" * 32
    svc = next((s for s in _pages(f"{SYNC}/Services?PageSize=100", "services")
                if s.get("friendly_name") == name), None)
    if not svc:
        svc = _tw("POST", f"{SYNC}/Services", form={"FriendlyName": name})
    sid = svc["sid"]
    try:
        mp = _tw("GET", f"{SYNC}/Services/{sid}/Maps/{map_name}")
    except VoiceError:
        mp = _tw("POST", f"{SYNC}/Services/{sid}/Maps", form={"UniqueName": map_name})
    return sid, mp["sid"]


def outcomes(service: str, map_sid: str) -> Iterator[dict]:
    """Items {key: CallSid, data: {outcome, digits, speech_match, answered_by, ts}}."""
    if fake():
        for sid, v in _fake_load().items():
            st, ab, oc = FAKE[v["to"][-1]]
            if oc:
                yield {"key": sid, "data": {"outcome": oc, "answered_by": ab}}
        return
    yield from _pages(f"{SYNC}/Services/{service}/Maps/{map_sid}/Items?PageSize=100", "items")


# ----------------------------------------------------------------------------
# Serverless (Functions + Assets): the call flow, no server of our own (ADR-0004)
# ----------------------------------------------------------------------------
def deploy_flow(*, functions: dict[str, bytes], assets: dict[str, tuple[bytes, str, str]], variables: dict[str, str],
                name: str = "sales-mama-voice", log=print) -> dict:
    """Create or reuse the Serverless service, upload functions (protected) and assets ({path: (bytes, visibility,
    content type)}), build, deploy.
    Returns {service_sid, environment_sid, domain, build_sid}."""
    if fake():
        return {"service_sid": "ZS" + "0" * 32, "environment_sid": "ZE" + "0" * 32,
                "domain": "sales-mama-voice-0000-production.twil.io", "build_sid": "ZB" + "0" * 32}
    try:
        svc = _tw("GET", f"{SERVERLESS}/Services/{name}")
    except VoiceError:
        svc = _tw("POST", f"{SERVERLESS}/Services", form={"UniqueName": name, "FriendlyName": name,
                                                           "IncludeCredentials": "true"})
    s = svc["sid"]
    envs = list(_pages(f"{SERVERLESS}/Services/{s}/Environments?PageSize=50", "environments"))
    env = next((e for e in envs if e.get("unique_name") == "production"), None) or \
        _tw("POST", f"{SERVERLESS}/Services/{s}/Environments", form={"UniqueName": "production",
                                                                      "DomainSuffix": "production"})
    fn_ids = {f["friendly_name"]: f["sid"] for f in _pages(f"{SERVERLESS}/Services/{s}/Functions?PageSize=50", "functions")}
    as_ids = {a["friendly_name"]: a["sid"] for a in _pages(f"{SERVERLESS}/Services/{s}/Assets?PageSize=100", "assets")}
    fv, av = [], []
    for path, body in functions.items():
        body, visibility = body if isinstance(body, tuple) else (body, "protected")
        fid = fn_ids.get(path) or _tw("POST", f"{SERVERLESS}/Services/{s}/Functions", form={"FriendlyName": path})["sid"]
        r = _tw("POST", f"{UPLOAD}/Services/{s}/Functions/{fid}/Versions",
                raw=_multipart({"Path": path, "Visibility": visibility}, "Content", path.strip("/") + ".js",
                               body, "application/javascript"))
        fv.append(r["sid"])
        log(f"  function {path}")
    for path, (body, visibility, ctype) in assets.items():
        aid = as_ids.get(path) or _tw("POST", f"{SERVERLESS}/Services/{s}/Assets", form={"FriendlyName": path})["sid"]
        r = _tw("POST", f"{UPLOAD}/Services/{s}/Assets/{aid}/Versions",
                raw=_multipart({"Path": path, "Visibility": visibility}, "Content", path.rsplit("/", 1)[-1],
                               body, ctype))
        av.append(r["sid"])
    log(f"  {len(av)} assets")
    if not fv and not av:
        raise VoiceError("nothing to deploy")
    deps = json.dumps([{"name": "twilio", "version": "^5.0.0"}, {"name": "@twilio/runtime-handler", "version": "2.0.1"}])
    b = _tw("POST", f"{SERVERLESS}/Services/{s}/Builds",
            form=[("FunctionVersions", v) for v in fv] + [("AssetVersions", v) for v in av] + [("Dependencies", deps)])
    for _ in range(90):
        st = _tw("GET", f"{SERVERLESS}/Services/{s}/Builds/{b['sid']}/Status").get("status")
        if st == "completed":
            break
        if st == "failed":
            raise VoiceError(f"Twilio build {b['sid']} failed: see Functions → Services → {name} in the Console")
        time.sleep(4)
    else:
        raise VoiceError("Twilio build did not finish in 6 minutes")
    old = {v["key"]: v["sid"] for v in _pages(f"{SERVERLESS}/Services/{s}/Environments/{env['sid']}/Variables", "variables")}
    for k, v in variables.items():
        if k in old:
            _tw("POST", f"{SERVERLESS}/Services/{s}/Environments/{env['sid']}/Variables/{old[k]}", form={"Value": v})
        else:
            _tw("POST", f"{SERVERLESS}/Services/{s}/Environments/{env['sid']}/Variables", form={"Key": k, "Value": v})
    _tw("POST", f"{SERVERLESS}/Services/{s}/Environments/{env['sid']}/Deployments", form={"BuildSid": b["sid"]})
    env = _tw("GET", f"{SERVERLESS}/Services/{s}/Environments/{env['sid']}")
    return {"service_sid": s, "environment_sid": env["sid"], "domain": env.get("domain_name", ""), "build_sid": b["sid"]}


# ----------------------------------------------------------------------------
# Inworld TTS
# ----------------------------------------------------------------------------
def tts(text: str, *, voice: str, model: str, speaking_rate: float = 1.0) -> bytes:
    """MP3 bytes for text (at most 2,000 characters)."""
    if len(text) > 2000:
        raise VoiceError(f"text is {len(text)} characters; Inworld takes at most 2,000 per request")
    if fake():
        return b"ID3FAKE" + hashlib.sha256(f"{voice}|{model}|{speaking_rate}|{text}".encode()).digest()
    r = _http("POST", INWORLD_TTS, auth=f"Basic {inworld_key()}",
              data={"text": text, "voiceId": voice, "modelId": model,
                    "audioConfig": {"audioEncoding": "MP3", "speakingRate": speaking_rate}})
    audio = r.get("audioContent")
    if not audio:
        raise VoiceError(f"Inworld returned no audio: {str(r)[:200]}")
    return base64.b64decode(audio)
