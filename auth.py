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


def generate_new_token() -> dict:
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
        "expires_at": (datetime.now() + timedelta(hours=23)).isoformat(),
    }
    TOKEN_FILE.write_text(json.dumps(payload, indent=2))
    return payload


def get_valid_token(force_refresh: bool = False) -> str:
    if not force_refresh and TOKEN_FILE.exists():
        data = json.loads(TOKEN_FILE.read_text())
        if datetime.fromisoformat(data["expires_at"]) > datetime.now():
            return data["access_token"]
    return generate_new_token()["access_token"]
