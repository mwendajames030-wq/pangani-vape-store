# Going live on `panganivapes.store`

## First, the honest part

A VPS is a rented machine in a data centre. It cannot be created on the phone —
someone has to sell you the compute. What you *can* do from here is:

- run the store on the phone behind a tunnel (already working), or
- push this exact code to a VPS in about ten minutes (everything is prepared), or
- run it on a free-tier cloud machine.

The domain is separate from all of that. A `.store` domain costs money wherever
you buy it — `panganivapes.store` is currently unregistered.

## Route A — no VPS, domain on the phone

Cheapest path. You only pay for the domain.

1. Buy `panganivapes.store` (Cloudflare Registrar, Namecheap, Porkbun — roughly
   $5–12 for the first year).
2. Add the domain to Cloudflare (free plan) and point the registrar's
   nameservers at Cloudflare.
3. On the phone:
   ```bash
   cloudflared tunnel login
   cloudflared tunnel create pangani
   cloudflared tunnel route dns pangani panganivapes.store
   cloudflared tunnel route dns pangani www.panganivapes.store
   ```
4. Edit the hostnames in `domain.sh` to `panganivapes.store`, then:
   ```bash
   ./domain.sh
   ```

Result: `https://panganivapes.store`, certificate handled by Cloudflare.
Catch: the phone must stay online and the process running.

## Route B — free real VPS (Oracle Cloud Always Free)

The only genuinely free always-on VPS worth using: ARM Ampere, up to 4 OCPU /
24 GB RAM, 200 GB disk, no monthly charge. A card is required for identity
verification; the Always Free resources are not billed.

1. Sign up at `cloud.oracle.com`, pick a home region close to Kenya
   (Johannesburg or Frankfurt).
2. Create an instance: Ubuntu 24.04, VM.Standard.A1.Flex, 2 OCPU / 12 GB is
   plenty.
3. Open ports 80 and 443 in the subnet security list **and** on the instance:
   ```bash
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```
4. Point an A record for `panganivapes.store` and `www` at the instance's
   public IP.

## Route C — cheap paid VPS

Hetzner CX22 (~€3.79/mo), Contabo, DigitalOcean ($4/mo), Vultr. Any 1 GB
Ubuntu box is enough for this store.

## Server setup (Routes B and C)

```bash
sudo apt update && sudo apt install -y python3-venv nginx rsync
sudo adduser --system --group --home /srv/pangani pangani
sudo mkdir -p /srv/pangani && sudo chown pangani:pangani /srv/pangani
```

From the phone:

```bash
./deploy/push.sh ubuntu@YOUR_SERVER_IP
```

Then on the server:

```bash
sudo -u pangani python3 -m venv /srv/pangani/.venv
sudo -u pangani /srv/pangani/.venv/bin/pip install -r /srv/pangani/requirements.txt
sudo -u pangani PANGA_SEED=1 /srv/pangani/.venv/bin/python -c "import wsgi"
```

Set real secrets in `/etc/systemd/system/pangani.service` (copy
`deploy/pangani.service`), then:

```bash
sudo cp /srv/pangani/deploy/nginx.conf /etc/nginx/sites-available/pangani
sudo ln -s /etc/nginx/sites-available/pangani /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo systemctl daemon-reload
sudo systemctl enable --now pangani
sudo nginx -t && sudo systemctl reload nginx
```

HTTPS:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d panganivapes.store -d www.panganivapes.store
```

## Docker instead

```bash
docker build -t pangani .
docker run -d --name pangani -p 5000:5000 \
  -v pangani-data:/app/data \
  -v pangani-uploads:/app/static/uploads \
  -e PANGA_SECRET="$(openssl rand -hex 32)" \
  -e PANGA_ADMIN_PASSWORD='your-strong-password' \
  --restart unless-stopped pangani
```

Put nginx (or Caddy) in front for TLS.

## Environment variables

| Variable | Purpose |
|---|---|
| `PANGA_SECRET` | Flask session signing key — set this in production |
| `PANGA_ADMIN_PASSWORD` | Sets/resets the admin password on boot |
| `PANGA_ADMIN_USER` | Admin username (default `admin`) |
| `PANGA_DB` | SQLite file path (ignored when `DATABASE_URL` is set) |
| `DATABASE_URL` | PostgreSQL connection string |
| `PANGA_UPLOADS` | Upload directory path |
| `PANGA_SEED` | `1` seeds the demo catalog on first boot |
| `RESEND_API_KEY` | Resend API key — sends verification codes by email (free 100/day) |
| `PANGA_SMTP_HOST` | SMTP host alternative to Resend (e.g. `smtp-relay.brevo.com`) |
| `PANGA_SMTP_PORT` | SMTP port (default `587`) |
| `PANGA_SMTP_USER` | SMTP username / login |
| `PANGA_SMTP_PASS` | SMTP password or app password |
| `PANGA_MAIL_FROM` | From address on verification emails |
| `AT_USERNAME` | Africa's Talking username — sends verification codes by SMS |
| `AT_API_KEY` | Africa's Talking API key |
| `AT_SENDER` | Optional SMS sender ID / shortcode |
| `PANGA_REQUIRE_VERIFICATION` | `1` blocks checkout until the account is verified. Defaults to `1` when an email/SMS provider is configured, `0` otherwise |

## Backups

Everything that matters is two paths:

```bash
sqlite3 /srv/pangani/store.db ".backup /srv/pangani/backup.db"
tar czf pangani-$(date +%F).tar.gz /srv/pangani/backup.db /srv/pangani/static/uploads
```

Put that in a daily cron and copy it off the machine.

## Go-live checklist

- [ ] Domain registered and nameservers on Cloudflare
- [ ] `PANGA_SECRET` set to a random 64-char value
- [ ] `PANGA_ADMIN_PASSWORD` changed from the default
- [ ] HTTPS certificate active, HTTP redirects
- [ ] Database + uploads on persistent storage
- [ ] Daily backup running
- [ ] Payment provider connected (M-Pesa STK push is still a stub)
