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

# In-memory cache so the token survives Streamlit reruns & fragments
@st.cache_resource
def _token_cache() -> dict:
    return {"access_token": None, "expires_at": None, "last_attempt": None}


def generate_new_token() -> dict:
    cache = _token_cache()
    now = datetime.now()

    # Dhan rate limit: token can only be generated once every 2 minutes
    if cache["last_attempt"] and (now - cache["last_attempt"]) < timedelta(minutes=2, seconds=5):
        if cache["access_token"]:
            return cache
        wait_sec = int(125 - (now - cache["last_attempt"]).total_seconds())
        raise RuntimeError(f"Dhan cooldown active. Please wait {wait_sec} seconds and refresh.")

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
        raise RuntimeError(f"Token generation failed: {data}")

    payload = {
        "access_token": access_token,
        "expires_at": (now + timedelta(hours=23)).isoformat(),
    }
    cache["access_token"] = payload["access_token"]
    cache["expires_at"] = payload["expires_at"]
    try:
        TOKEN_FILE.write_text(json.dumps(payload, indent=2))
    except Exception:
        pass
    return payload


def get_valid_token(force_refresh: bool = False) -> str:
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
