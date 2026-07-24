# getused — Ops Utility Scripts & Monitoring Stack

A grab-bag of **small operational scripts** and a **Docker Compose monitoring stack** (Prometheus + Alertmanager + Grafana + custom exporters) collected from day-to-day DevOps work. Self-described as "Little things / Nothing useful" — a personal toolbox.

## 📦 What's Inside

### Scripts (root)
| File | Purpose |
|------|---------|
| `checkfile.py` | Compares two files by MD5 hash and prints each digest (Python 2 syntax). |
| `transactions_exporter.py` | **Prometheus exporter** exposing daily transaction metrics (`trx_daily_total/sukses/gagal/pending/open`) queried from PostgreSQL/MySQL. |
| `zimbra_resend_mail.sh` | Loops over a Zimbra account list and re-delivers quarantined messages to each mailbox. |
| `restart_tomcat.sh` | Helper to restart a Tomcat service. |
| `sample.htm` | Sample HTML snippet. |

### `compose.yml` — Monitoring Stack
Brings up a full observability stack:
- **Prometheus** (`:9090`) — scraping + rule evaluation
- **Alertmanager** (`:9093`) — alert routing
- **Grafana** (see `grafana/compose.yml`)
- **Blackbox Exporter** (`:9115`) — ICMP/HTTP probing
- **trx-exporter** (`:9981`) — custom transaction metrics
- **trx-remittance** (`:9982`) — custom remittance metrics (image `bagusajah/rasuna:trxremit`)

A second Prometheus-only compose lives at `prometheus/compose.yml`.

## 🚀 Usage

```bash
# Spin up the monitoring stack
docker compose -f compose.yml up -d

# Run the file-hash comparison
python checkfile.py fileA fileB
```

## 🛠️ Tech Stack

Python 2/3, `prometheus_client`, `psycopg2`, `pymysql`, Bash, Docker Compose, Prometheus, Grafana, Alertmanager.

## ⚠️ Security Note

`transactions_exporter.py` and related exporters contain **hardcoded database credentials**. Before reusing any of this code, move secrets into environment variables or a secrets manager and **rotate any credentials** that may have been exposed in the git history.

## 📜 License

Personal/internal scripts — no explicit license.
