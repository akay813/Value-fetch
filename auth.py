import json
from datetime import datetime, timedelta
from pathlib import Path
import pyotp
import requests
import streamlit as st

TOKEN_FILE = Path("token.json")
CLIENT_ID = st.secrets["DHAN_CLIENT_ID"]
PIN = st.secrets["DHAN_PIN"]
TOTP_SECRET = st.secrets["DHAN_TOTP_SECRET"]


@st.cache_resource
def _token_cache() -> dict:
    return {
        "access_token": None,
        "expires_at": None,
        "last_attempt": None,
        "last_error": None,
    }


def generate_new_token() -> dict:
    cache = _token_cache()
    now = datetime.now()

    # If a valid token exists in cache, never hit Dhan auth endpoint
    if cache["access_token"] and cache["expires_at"]:
        if datetime.fromisoformat(cache["expires_at"]) > now:
            return cache

    # Cooldown guard: only wait if we recently hit Dhan's auth API
    if cache["last_attempt"]:
        elapsed = (now - cache["last_attempt"]).total_seconds()
        if elapsed < 125:
            wait_sec = max(1, int(125 - elapsed))
            raise RuntimeError(
                f"Dhan cooldown active ({wait_sec}s left). "
                "Do NOT refresh—wait until the timer ends, or paste a token into Streamlit Secrets as DHAN_ACCESS_TOKEN."
            )

    cache["last_attempt"] = now

    totp = pyotp.TOTP(TOTP_SECRET).now()
    url = "https://auth.dhan.co/app/generateAccessToken"
    params = {
        "dhanClientId": CLIENT_ID,
        "pin": PIN,
        "totp": totp,
    }
    resp = requests.post(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    access_token = data.get("accessToken")
    if not access_token:
        cache["last_error"] = str(data)
        raise RuntimeError(f"Token generation failed: {data}")

    payload = {
        "access_token": access_token,
        "expires_at": (now + timedelta(hours=23)).isoformat(),
    }
    cache["access_token"] = payload["access_token"]
    cache["expires_at"] = payload["expires_at"]
    cache["last_error"] = None
    try:
        TOKEN_FILE.write_text(json.dumps(payload, indent=2))
    except Exception:
        pass
    return payload


def get_valid_token(force_refresh: bool = False) -> str:
    # 1. Manual override via Streamlit Secrets (instant, zero cooldown)
    manual_token = st.secrets.get("DHAN_ACCESS_TOKEN")
    if manual_token and not force_refresh:
        return manual_token

    cache = _token_cache()
    now = datetime.now()

    if not force_refresh and cache["access_token"] and cache["expires_at"]:
        if datetime.fromisoformat(cache["expires_at"]) > now:
            return cache["access_token"]

    if not force_refresh and TOKEN_FILE.exists():
        try:
            data = json.loads(TOKEN_FILE.read_text())
            if datetime.fromisoformat(data["expires_at"]) > now:
                cache["access_token"] = data["access_token"]
                cache["expires_at"] = data["expires_at"]
                return data["access_token"]
        except Exception:
            pass

    return generate_new_token()["access_token"]
