"""One-time helper: turn a Zoho Self Client grant code into a refresh token.
Usage:  python get_zoho_token.py
"""
import json, urllib.parse, urllib.request

print("Paste the values from https://api-console.zoho.com (Self Client).")
cid = input("Client ID: ").strip()
sec = input("Client Secret: ").strip()
code = input("Grant code (generated with scope ZohoMail.messages.CREATE,ZohoMail.accounts.READ): ").strip()
dc = input("Accounts domain [accounts.zoho.com] (use accounts.zoho.in / .eu if Zoho shows that): ").strip() or "accounts.zoho.com"
data = urllib.parse.urlencode({"grant_type": "authorization_code", "client_id": cid, "client_secret": sec, "code": code}).encode()
res = json.loads(urllib.request.urlopen(f"https://{dc}/oauth/v2/token", data=data).read())
if "refresh_token" not in res:
    raise SystemExit(f"Zoho answered: {res}\nThe grant code lasts only a few minutes; generate a new one and run again.")
print("\nPut these in Render -> Environment:")
print("ZOHO_CLIENT_ID     =", cid)
print("ZOHO_CLIENT_SECRET =", sec)
print("ZOHO_REFRESH_TOKEN =", res["refresh_token"])
if dc != "accounts.zoho.com":
    print("ZOHO_ACCOUNTS_URL  = https://" + dc)
    print("ZOHO_MAIL_URL      = https://" + dc.replace("accounts", "mail"))
