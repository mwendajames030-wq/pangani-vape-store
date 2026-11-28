# Pangani &amp; Kilimani Vape Stores

A full marketplace storefront built with Flask + SQLite + vanilla HTML/CSS.
Black-and-gold skin, Jumia-style information architecture: catalog, search and
filters, accounts, cart, checkout, order tracking, reviews, wishlist, coupons,
and a complete admin back office.

## Run

```bash
pip install flask pillow
./start.sh               # detached, survives shell exit
python app.py            # or run in foreground
```

First boot creates `store.db` and the default categories. To load the demo
catalog (44 products across 12 categories):

```bash
python app.py --seed
```

Stop the detached server with `pkill -f "python app.py"`.

## Addresses

| What | Command | Result |
|------|---------|--------|
| Local | `python app.py` | `http://127.0.0.1:5000` |
| Named on your Wi-Fi | `./lan.sh` | `http://pangani.<your-ip>.nip.io:5000` |
| Public, random URL | `./tunnel.sh` | `https://<random>.trycloudflare.com` |
| Public, permanent (free) | `./stable.sh name.ngrok-free.app` | fixed URL, never changes |
| Real domain | `./domain.sh` | `https://pangani.store` |
| Keep-alive | `setsid nohup bash supervise.sh > supervise.log 2>&1 &` | restarts app + tunnel if they die |

Quick tunnels (`tunnel.sh`) generate a fresh random hostname on every restart —
that is how Cloudflare's free quick tunnels work. `stable.sh` uses an ngrok
static domain, which stays the same forever on the free plan. Add it once:

```bash
# 1. free account at https://dashboard.ngrok.com
# 2. copy the authtoken, then:
ngrok config add-authtoken YOUR_TOKEN
# 3. dashboard -> Domains -> New Domain -> claim your free one
./stable.sh pangani.ngrok-free.app
```

`supervise.sh` remembers the domain in `.ngrok-domain` and restarts whatever
died. Termux autostart on boot lives in `~/.termux/boot/pangani.sh` (needs the
Termux:Boot app installed).

`tunnel.sh` uses a Cloudflare Quick Tunnel: free, HTTPS, no account, but the
URL changes every restart. `lan.sh` uses nip.io so the address looks like a
domain while staying on your local network.

### Getting `pangani.store`

A domain only resolves if it is registered and its DNS points somewhere. The
`.store` TLD is sold by any registrar (Cloudflare Registrar, Namecheap, Porkbun).

1. Buy `pangani.store`.
2. Add it to Cloudflare (free plan) and switch the registrar nameservers to the
   two Cloudflare gives you.
3. Install and authenticate the tunnel:
   ```bash
   pkg install cloudflared
   cloudflared tunnel login
   cloudflared tunnel create pangani
   cloudflared tunnel route dns pangani pangani.store
   cloudflared tunnel route dns pangani www.pangani.store
   ```
4. `./domain.sh` — the store is now on `https://pangani.store`, with a
   certificate Cloudflare manages.

The phone must stay online and the process running; this is a tunnel from the
phone, not a hosted server. For a store that stays up without the phone, see
**ORACLE.md** (free Oracle Cloud VM, step by step) and **DEPLOY.md** (Docker,
nginx, systemd, backups).

Reset everything:

```bash
rm store.db store.db-wal store.db-shm
python app.py --seed
```

## Database

The app runs on SQLite by default and switches to PostgreSQL when
`DATABASE_URL` is set:

```bash
# local
python app.py --seed

# postgres (Render, Neon, Supabase, a VPS)
export DATABASE_URL="postgresql://user:pass@host:5432/pangani"
PANGA_SEED=1 python app.py
```

The SQL layer adapts both dialects (parameter style, upserts, timestamps),
so the same code runs on either backend.

## Images

Product photography lives in `static/images/` (20 JPEGs, downloaded once):

```bash
python download_images.py
```

Seeded products reference those files; anything else falls back to generated
gold/black SVG art in `static/uploads/`.

## Accounts

| Role     | Where             | Credentials                          |
|----------|-------------------|--------------------------------------|
| Admin    | `/admin/login`    | `admin` / `PanganiAdmin2026!`        |
| Customer | `/register`       | any email + 6-char password          |

Admin login also requires the arithmetic CAPTCHA shown on the form.

## Account verification

New sign-ups get a 6-digit code and land on `/verify` until they enter it.

- **Phone numbers are normalised** to `2547XXXXXXXX` and are unique — one account per number.
- **Codes** expire after 10 minutes, allow 5 attempts, and can be resent once a minute.
- **Sending** uses Resend or SMTP for email, Africa's Talking for SMS.
- **No provider configured** → dev mode: the code prints to the server log and shows on `/verify`.
- **Checkout** is blocked until verified when `PANGA_REQUIRE_VERIFICATION=1`. This defaults to `1` only when a provider is configured, so a fresh clone still works.
- **Admin** can verify a customer manually from `/admin/customers`.

Existing accounts are grandfathered as verified on migration.

## What's inside

**Storefront**
- Home: hero carousel, category rail, flash sales with live countdown,
  top sellers, featured picks, new arrivals, recently viewed.
- Listing: category pages and search with brand, price, rating and discount
  filters, six sort modes, pagination.
- Product: gallery, live price/discount, stock state, delivery and seller
  panels, specs, rating breakdown, reviews, related items.
- Cart: quantity controls, coupon codes, free-delivery threshold.
- Checkout: saved addresses, guest checkout, COD / M-Pesa / card, order note.
- Orders: confirmation page, tracking timeline, public lookup by code + email.
- Account: overview, orders, addresses, wishlist, reviews.
- Age gate on nicotine/vape categories.

**Admin**
- Dashboard: revenue, orders, products, customers, low stock, best sellers.
- Products: create, edit, delete, image upload, sale/compare-at pricing,
  stock, featured flag, price history.
- Orders: status workflow (placed → processing → packed → shipped → delivered,
  or cancelled) with an event timeline.
- Categories, customers, reviews, coupons.

**Engineering**
- SQLite with WAL mode, busy timeout, foreign keys.
- Idempotent migrations (`PRAGMA table_info`) for older databases.
- CSRF token on every state-changing form, compared with `hmac.compare_digest`.
- Password hashing with `werkzeug.security`.
- Upload validation: extension + magic bytes + Pillow decode/re-encode.
- Atomic stock decrement at checkout (`UPDATE ... WHERE stock >= ?`).
- Catalog version counter in `meta`; `/api/products` exposes it and the
  storefront polls every 20s, updating prices/stock in place.
- Threaded Flask server, `0.0.0.0:5000`.

## Environment

`PANGA_SECRET` overrides the development session secret.

```bash
export PANGA_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
```

For a public deployment, put this behind `waitress` or `gunicorn` rather than
the Flask development server, and move the admin password into an environment
variable.
