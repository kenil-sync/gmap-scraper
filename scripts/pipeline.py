"""Merge the scraped parts, find emails, clean the list, write the final CSV files."""
import argparse, csv, glob, os, re, sys, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import find_emails as fe
import add_names

csv.field_size_limit(2**31 - 1)

JUNK = re.compile(r"email\.com|address\.com|mysite\.com|officite\.com|yourdomain|domain\.com|example\.|sentry|"
                  r"wixpress|godaddy|squarespace|wordpress|@2x|noreply|no-reply|donotreply", re.I)
DENTAL = re.compile(r"dent|orthodon|endodon|periodon|oral surg|prosthodon", re.I)
NOT_DENTAL = re.compile(r"laborator|supply|supplier|school", re.I)

FINAL_COLS = ["city", "title", "doctor_name", "doctor_last", "salutation", "name_source", "name_confidence",
              "name_note", "other_doctors", "category", "address", "phone", "website", "email",
              "email_matches_site", "review_rating", "review_count", "user_reviews", "link"]
ALL_COLS = ["title", "category", "address", "phone", "website", "review_rating",
            "review_count", "found_emails", "link"]

summary = []


def log(label, value):
    line = f"{label}: {value}"
    print(line, flush=True)
    summary.append((label, value))


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def review_count(r):
    try:
        return int(float(r.get("review_count") or 0))
    except ValueError:
        return 0


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def host_of(website):
    w = (website or "").strip()
    if not w:
        return ""
    if "://" not in w:
        w = "http://" + w
    try:
        h = urlparse(w).netloc.lower().split(":")[0]
    except ValueError:
        return ""
    return re.sub(r"^www\.", "", h)


def merge_parts(parts_dir):
    rows, seen = [], set()
    files = sorted(glob.glob(os.path.join(parts_dir, "*.csv")))
    for path in files:
        part = read_csv(path)
        log(f"Part {os.path.basename(path)}", f"{len(part)} rows")
        for r in part:
            key = r.get("link", "")
            if key and key in seen:
                continue
            seen.add(key)
            rows.append(r)
    log("Part files found", len(files))
    return rows


def add_emails(rows):
    sites = sorted({r.get("website", "").strip() for r in rows if r.get("website", "").strip()})
    result, done, t0 = {}, 0, time.time()
    with ThreadPoolExecutor(max_workers=20) as ex:
        futs = {ex.submit(fe.work, s): s for s in sites}
        for fut in as_completed(futs):
            result[futs[fut]] = fut.result()
            done += 1
            if done % 100 == 0 or done == len(sites):
                hits = sum(1 for v in result.values() if v)
                print(f"  emails: {done}/{len(sites)} sites checked, {hits} with email, {int(time.time() - t0)}s", flush=True)
    for r in rows:
        r["found_emails"] = result.get(r.get("website", "").strip(), "")
    return rows


def mx_ok(domain):
    try:
        import dns.resolver, dns.exception
    except ImportError:
        return True
    res = dns.resolver.Resolver()
    res.lifetime = 6
    for _ in range(2):
        try:
            return len(res.resolve(domain, "MX")) > 0
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return False
        except (dns.exception.Timeout, dns.resolver.NoNameservers):
            continue
        except Exception:
            return True
    return True  # DNS trouble: keep the lead rather than drop it


def check_domains(domains):
    with ThreadPoolExecutor(max_workers=20) as ex:
        return dict(zip(domains, ex.map(mx_ok, domains)))


def clean(rows, city):
    rows = [r for r in rows if r.get("found_emails")]
    log("Script found an email", len(rows))

    rows = [r for r in rows if DENTAL.search(r.get("category", "")) and not NOT_DENTAL.search(r.get("category", ""))]
    log("Dental categories only", len(rows))

    rows.sort(key=lambda r: -review_count(r))
    seen, kept = set(), []
    for r in rows:
        k = (norm(r.get("title")), norm(r.get("address")))
        if k not in seen:
            seen.add(k)
            kept.append(r)
    rows = kept
    log("After removing same name + address", len(rows))

    out = []
    for r in rows:
        host = host_of(r.get("website"))
        emails = [e for e in r["found_emails"].split(";") if e and not JUNK.search(e)]
        same = next((e for e in emails if host and (e.endswith("@" + host) or e.endswith("." + host))), None)
        pick = same or (emails[0] if emails else "")
        if pick:
            r["email"], r["email_matches_site"] = pick, bool(same)
            out.append(r)
    rows = out
    log("Usable email after junk removal", len(rows))

    rows.sort(key=lambda r: (not r["email_matches_site"], -review_count(r)))
    seen, kept = set(), []
    for r in rows:
        k = r["email"].lower()
        if k not in seen:
            seen.add(k)
            kept.append(r)
    rows = kept
    log("After removing duplicate emails", len(rows))

    domains = sorted({r["email"].split("@")[-1].lower() for r in rows})
    ok = check_domains(domains)
    bad = [d for d, v in ok.items() if not v]
    rows = [r for r in rows if ok.get(r["email"].split("@")[-1].lower(), True)]
    log("After mail-server check", f"{len(rows)} (dead domains removed: {len(bad)})")
    log("Email matches the clinic's own website", sum(1 for r in rows if r["email_matches_site"]))

    for r in rows:
        r["city"] = city
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--parts-dir", default="parts")
    ap.add_argument("--out-dir", default="final")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)

    rows = merge_parts(a.parts_dir)
    if not rows:
        print("No rows found in the part files. Nothing to do.")
        sys.exit(1)
    log("Unique clinics after merge", len(rows))
    log("Clinics with a website", sum(1 for r in rows if r.get("website", "").strip()))

    rows = add_emails(rows)
    write_csv(os.path.join(a.out_dir, f"{a.city}-all-clinics.csv"), rows, ALL_COLS)

    final = clean(rows, a.city)
    if os.environ.get("SKIP_NAMES") != "1":
        try:
            print("Finding doctor names...", flush=True)
            final = add_names.enrich(final)
            named = [r for r in final if r.get("doctor_name")]
            log("Leads with a doctor name", f"{len(named)} of {len(final)}")
            for src, n in sorted(Counter(r["name_source"] for r in named).items()):
                log(f"  name from {src}", n)
            for conf, n in sorted(Counter(r["name_confidence"] for r in named).items()):
                log(f"  name confidence {conf}", n)
        except Exception as e:  # never lose the lead list because of the name step
            print(f"Name step failed, saving the list without names: {e}", flush=True)
    write_csv(os.path.join(a.out_dir, f"{a.city}-outreach-final.csv"), final, FINAL_COLS)
    log("FINAL LEADS", len(final))

    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"### {a.city}: pipeline counts\n\n| Stage | Count |\n|---|---|\n")
            for k, v in summary:
                f.write(f"| {k} | {v} |\n")


if __name__ == "__main__":
    main()
