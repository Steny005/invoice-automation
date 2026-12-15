# Sending invoices from contact@cristus.sg (free, no password needed)

The app sends email through the Zoho Mail API over HTTPS. This works on Zoho's free
plan and on Render's free plan. One-time setup, about 10 minutes.

## 1. Create a Self Client in Zoho
1. Log in to Zoho as **contact@cristus.sg**, then open https://api-console.zoho.com
2. Click **Get started** (or **Add Client**) and choose **Self Client**, then **Create**, **OK**.
3. Open the **Client Secret** tab. Copy the **Client ID** and **Client Secret**.

## 2. Generate a grant code
1. Open the **Generate Code** tab.
2. Scope: `ZohoMail.messages.CREATE,ZohoMail.accounts.READ`
3. Time duration: **10 minutes**. Scope description: `invoice app`.
4. Click **Create** and copy the code. It is valid only for those 10 minutes, so do step 3 right away.

## 3. Turn the code into a refresh token
On your computer, in the project folder:

    python get_zoho_token.py

Paste the Client ID, Client Secret and the grant code when asked.
If Zoho's address bar showed `accounts.zoho.in` or `.eu` when you logged in, type that
domain when asked; otherwise press Enter.
The script prints the values for Render. (The refresh token does not expire.)

## 4. Put the values in Render
Service -> **Environment** -> add:

| Key | Value |
|---|---|
| ZOHO_CLIENT_ID | from step 1 |
| ZOHO_CLIENT_SECRET | from step 1 |
| ZOHO_REFRESH_TOKEN | from step 3 |

(`render.yaml` already sets `ALLOW_DEMO_EMAIL=true` so the demo can send.)
**Save, rebuild and deploy.** Approve an order with your own email as the customer email
and check the invoice arrives with the PDF attached.

## If it fails
- "invalid_code": the grant code expired. Generate a new one (step 2) and rerun step 3.
- "Zoho API 401": the refresh token or client values are wrong; redo steps 1-3.
- "no mail accounts": the Self Client was made while logged in as a different Zoho user.
