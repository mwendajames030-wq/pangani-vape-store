# Oracle Cloud — step by step

Goal: the store running on a free always-on Ubuntu VM, reachable at
`https://panganivapes.store`.

You need: an Oracle Cloud account, a card for identity verification (Always Free
resources are not charged), and the domain.

---

## 1. Account

1. Go to `cloud.oracle.com/free` → **Start for free**.
2. Country: Kenya. Use a real email and phone.
3. **Home region** — choose **Johannesburg** (closest low latency) or
   **Frankfurt**. This cannot be changed later.
4. Card verification: a temporary ~$1 hold, released. Always Free resources are
   not billed.

---

## 2. SSH key (on the phone)

```bash
ssh-keygen -t ed25519 -f ~/.ssh/oracle -N ""
cat ~/.ssh/oracle.pub
```

Copy the whole `ssh-ed25519 ...` line. You will paste it while creating the
instance.

---

## 3. Create the instance

Console → **Compute → Instances → Create instance**.

| Field | Value |
|---|---|
| Name | `pangani` |
| Image | Canonical Ubuntu 24.04 |
| Shape | **VM.Standard.A1.Flex** — 2 OCPU, 12 GB |
| Primary VNIC | assign public IPv4: **yes** |
| SSH keys | paste the `.pub` line |
| Boot volume | 50–100 GB |

If A1 shows **out of capacity**, either retry in a different availability
domain, or pick **VM.Standard.E2.1.Micro** (AMD, 1 GB — also Always Free, enough
for this store).

Wait for state **Running**, then copy the **Public IP address**.

---

## 4. Open the web ports

Two layers on Oracle:

**a) Security list** — Instance → Primary VNIC → Subnet → Security list →
Add ingress rules:

| Source | Protocol | Destination port |
|---|---|---|
| `0.0.0.0/0` | TCP | 80 |
| `0.0.0.0/0` | TCP | 443 |

**b) Instance firewall** — handled by `bootstrap.sh` (it inserts the iptables
rules Oracle's Ubuntu image ships with).

---

## 5. Connect

```bash
chmod 600 ~/.ssh/oracle
ssh -i ~/.ssh/oracle ubuntu@YOUR_PUBLIC_IP
```

If it hangs: the security list has no port 22 rule (default VCN has one), or the
key permissions are too open.

---

## 6. Ship the app

From the phone, in the project directory:

```bash
./deploy/push.sh ubuntu@YOUR_PUBLIC_IP
```

Then on the server:

```bash
cd /srv/pangani
sudo bash deploy/bootstrap.sh panganivapes.store
```

That script installs Python, nginx, gunicorn, certbot; creates the `pangani`
user; generates `PANGA_SECRET` and a random admin password into
`/etc/pangani.env`; seeds the catalog; starts the service; opens 80/443.

At the end it prints the admin password. Save it.

Check:

```bash
curl -I http://127.0.0.1:5000
sudo systemctl status pangani
sudo journalctl -u pangani -n 30 --no-pager
```

---

## 7. Domain

1. Buy `panganivapes.store` (Cloudflare Registrar is the simplest — at-cost,
   free DNS, free TLS).
2. In Cloudflare DNS add:

| Type | Name | Content | Proxy |
|---|---|---|---|
| A | `@` | YOUR_PUBLIC_IP | DNS only (grey cloud) |
| A | `www` | YOUR_PUBLIC_IP | DNS only (grey cloud) |

Keep it **DNS only** until the certificate is issued — proxying can interfere
with the HTTP-01 challenge.

3. Once `ping panganivapes.store` shows the Oracle IP:

```bash
sudo certbot --nginx -d panganivapes.store -d www.panganivapes.store
```

Certbot rewrites the nginx config and sets up renewal. Then you can turn the
orange cloud back on if you want Cloudflare's proxy.

---

## 8. Afterwards

Update the store after code changes:

```bash
./deploy/push.sh ubuntu@YOUR_PUBLIC_IP
```

Backups (add to `crontab -e`):

```bash
0 3 * * * sqlite3 /srv/pangani/data/store.db ".backup /srv/pangani/data/backup.db" && tar czf /srv/pangani/data/pangani-$(date +\%F).tar.gz /srv/pangani/data/backup.db /srv/pangani/static/uploads
```

---

## Troubleshooting

**`Permission denied (publickey)`**
Wrong key or wrong user. Oracle Ubuntu images use `ubuntu`, not `root`.

**Site times out, SSH works**
Ports closed. Check both the security list and:
```bash
sudo iptables -L INPUT -n | grep -E '80|443'
```

**502 from nginx**
Gunicorn is down: `sudo journalctl -u pangani -n 50 --no-pager`.

**Certbot: challenge failed**
DNS not propagated or Cloudflare proxy is on. Set the record to DNS only, wait,
retry.

**Out of capacity on A1**
Retry, switch availability domain, or use `VM.Standard.E2.1.Micro`.

**Admin password lost**
```bash
sudo grep PANGA_ADMIN_PASSWORD /etc/pangani.env
```
