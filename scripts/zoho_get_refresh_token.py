#!/usr/bin/env python3
"""Swap a Zoho "Self Client" grant code for a refresh token, and save it in .env.zoho.

  python3 scripts/zoho_get_refresh_token.py --code 1000.abc...   [--env-file .env.zoho]

The grant code comes from the Zoho API Console (Self Client > Generate Code) and only
works for a few minutes, once. ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET and ZOHO_ACCOUNTS_URL
are read from the env file. See docs/zoho-setup.md.
"""
import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from zoho_api import load_settings  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", required=True, help="grant code from the Zoho API Console")
    ap.add_argument("--env-file", default=".env.zoho")
    args = ap.parse_args()

    if not os.path.exists(args.env_file):
        sys.exit(f"{args.env_file} not found. Copy .env.zoho.example to {args.env_file} and fill in the client id and secret first.")
    s = load_settings(args.env_file)
    qs = urllib.parse.urlencode({"grant_type": "authorization_code", "client_id": s["ZOHO_CLIENT_ID"],
                                 "client_secret": s["ZOHO_CLIENT_SECRET"], "code": args.code})
    req = urllib.request.Request(f"{s['ZOHO_ACCOUNTS_URL']}/oauth/v2/token?{qs}", method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.loads(r.read())
    if "refresh_token" not in body:
        sys.exit(f"Zoho didn't return a refresh token: {body}\n"
                 "Grant codes expire after a few minutes and work once; check the data centre in ZOHO_ACCOUNTS_URL too.")

    text = open(args.env_file).read()
    line = f"ZOHO_REFRESH_TOKEN={body['refresh_token']}"
    text = re.sub(r"(?m)^ZOHO_REFRESH_TOKEN=.*$", line, text) if re.search(r"(?m)^ZOHO_REFRESH_TOKEN=", text) else text + f"\n{line}\n"
    with open(args.env_file, "w") as f:
        f.write(text)
    print(f"Saved the refresh token in {args.env_file}.")
    print(f"API domain for this account: {body.get('api_domain')}  (ZOHO_API_URL should match it)")


if __name__ == "__main__":
    main()
