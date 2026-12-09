import csv, re, sys, html, requests, urllib3
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse, unquote

urllib3.disable_warnings()

EMAIL = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
CF = re.compile(r'data-cfemail="([0-9a-fA-F]+)"')
HREF = re.compile(r'href=["\']([^"\'#]+)["\']', re.I)
BAD = ("png", "jpg", "jpeg", "gif", "svg", "webp", "wixpress", "sentry", "example.",
       "domain.com", "yourname", "@email.com", "@address.com", "@mysite.com",
       "@officite.com", "godaddy", "squarespace", "noreply", "no-reply", "donotreply", "@2x")
FIXED = ["/contact", "/contact-us", "/contact-us/", "/about", "/about-us", "/team", "/our-team"]
WORDS = ("contact", "about", "team", "staff", "office", "location", "appointment", "schedule")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
     "Accept-Language": "en-US,en;q=0.9"}

def decode_cf(h):
    try:
        k = int(h[:2], 16)
        return "".join(chr(int(h[i:i + 2], 16) ^ k) for i in range(2, len(h), 2))
    except Exception:
        return ""

def fetch(url):
    for verify in (True, False):
        try:
            r = requests.get(url, headers=H, timeout=(5, 10), verify=verify)
            return r.text if r.status_code == 200 else ""
        except requests.exceptions.SSLError:
            continue
        except Exception:
            return ""
    return ""

def extract(text):
    if not text:
        return set()
    text = html.unescape(text)
    found = set()
    for h in CF.findall(text):
        e = decode_cf(h)
        if "@" in e:
            found.add(e)
    for m in re.findall(r"mailto:([^\"'?>\s]+)", text, re.I):
        found.update(EMAIL.findall(unquote(m)))
    found.update(EMAIL.findall(text))
    out = set()
    for e in found:
        e = e.lower().strip(".")
        if not any(b in e for b in BAD):
            out.add(e)
    return out

def emails_for(site):
    if not site:
        return ""
    if not site.startswith("http"):
        site = "https://" + site
    host = re.sub(r"^www\.", "", urlparse(site).netloc.lower())
    home = fetch(site)
    if not home and site.startswith("https://"):
        home = fetch("http://" + site[len("https://"):])
    if not home:
        return ""
    found = extract(home)
    if not found:
        urls = []
        for href in HREF.findall(home):
            u = urljoin(site, href)
            n = re.sub(r"^www\.", "", urlparse(u).netloc.lower())
            if n == host and any(w in u.lower() for w in WORDS):
                urls.append(u)
        urls += [urljoin(site, p) for p in FIXED]
        seen, tried = {site}, 0
        for u in urls:
            if u in seen:
                continue
            seen.add(u)
            tried += 1
            if tried > 6:
                break
            found |= extract(fetch(u))
            if found:
                break
    same = sorted(e for e in found if e.endswith("@" + host) or e.endswith("." + host))
    rest = sorted(found - set(same))
    return ";".join(same + rest)

def work(s):
    try:
        return emails_for(s)
    except Exception:
        return ""

if __name__ == "__main__":
    IN, OUT = sys.argv[1], sys.argv[2]
    with open(IN, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    sites = sorted({r.get("website", "").strip() for r in rows if r.get("website", "").strip()})
    with ThreadPoolExecutor(max_workers=20) as ex:
        result = dict(zip(sites, ex.map(work, sites)))
    for r in rows:
        r["found_emails"] = result.get(r.get("website", "").strip(), "")
    fields = [k for k in rows[0].keys() if k != "found_emails"] + ["found_emails"]
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print("clinics:", len(rows), "| with email:", sum(1 for r in rows if r["found_emails"]))
