import csv, re, sys, requests
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

IN, OUT = sys.argv[1], sys.argv[2]
EMAIL = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
BAD = ("png", "jpg", "jpeg", "gif", "svg", "webp", "wixpress", "sentry", "example.", "domain.com", "yourname", "@email.com", "@address.com", "@mysite.com", "@officite.com")
PATHS = ["", "/contact", "/contact-us", "/about", "/about-us"]
H = {"User-Agent": "Mozilla/5.0"}

def emails_for(site):
    if not site:
        return ""
    if not site.startswith("http"):
        site = "https://" + site
    found = set()
    for p in PATHS:
        try:
            r = requests.get(urljoin(site, p), headers=H, timeout=8)
            if r.status_code == 200:
                for e in EMAIL.findall(r.text):
                    e = e.lower().strip(".")
                    if not any(b in e for b in BAD):
                        found.add(e)
        except Exception:
            pass
        if found:
            break
    return ";".join(sorted(found))

with open(IN, newline="", encoding="utf-8-sig") as f:
    rows = list(csv.DictReader(f))

sites = sorted({r.get("website", "").strip() for r in rows if r.get("website", "").strip()})
with ThreadPoolExecutor(max_workers=15) as ex:
    result = dict(zip(sites, ex.map(emails_for, sites)))

for r in rows:
    r["found_emails"] = result.get(r.get("website", "").strip(), "")

with open(OUT, "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)

print("clinics:", len(rows), "| with email:", sum(1 for r in rows if r["found_emails"]))
