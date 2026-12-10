"""Add a doctor / owner name to each lead.
Order: 1) clinic title  2) clinic website  3) CMS NPI Registry (for clinics still missing a name)."""
import argparse, csv, html, random, re, sys, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests, urllib3

csv.field_size_limit(2**31 - 1)
urllib3.disable_warnings()

TOK = r"[A-Z][a-zA-Z'’\-]+"
INIT = r"(?:\s+[A-Z](?![\w'’\-])\.?)?"
P_DR = re.compile(r"\b(?:Dr|DR)\.?\s+(" + TOK + INIT + r"(?:\s+" + TOK + r")?)")
P_CRED = re.compile(r"\b(" + TOK + INIT + r"\s+" + TOK + r")\s*(,?)\s*(?:D\.?D\.?S|D\.?M\.?D)\b")
STOP = set("""dental dentistry dentist dentists family cosmetic care clinic center centre office offices smile smiles
associates group practice orthodontics orthodontist orthodontic pediatric pediatrics general implant implants oral
surgery surgeon health medical studio spa and of the new best perfect modern gentle advanced complete total
express emergency urgent affordable downtown north south east west wellness
specialists specialist services service professional professionals pllc llc inc ltd pc sc""".split())
OWNER = re.compile(r"owner|founder|founded|principal|established|practice owner|started the practice", re.I)
LINK_WORDS = ("about", "team", "doctor", "dentist", "meet", "staff", "provider", "our-")
FIXED = ["/about", "/about-us", "/meet-the-doctor", "/meet-the-team", "/our-team", "/team", "/our-doctors"]
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
     "Accept-Language": "en-US,en;q=0.9"}
NPI_URL = "https://npiregistry.cms.hhs.gov/api/"
OWNER_TITLE = re.compile(r"owner|president|ceo|member|partner|dentist|dds|dmd|principal|managing|director|chief", re.I)
STAFF_TITLE = re.compile(r"office manager|administrator|billing|practice manager|manager|secretary|assistant", re.I)

OUT_COLS = ["doctor_name", "doctor_last", "salutation", "name_source", "name_confidence", "name_note", "other_doctors"]


JUNK = set("""our we meet want is was has have are had his her their your you call contact schedule book thank thanks
please welcome patients patient team staff doctor doctors joined graduated received earned completed born loves enjoys
believes offers provides specializes practices treats sees dr drs in at on for with to from by as if will can also now
here there then when where who why how this that these those feel good great about more learn read view see make
request appointment free same day it its he she they them an a or but not no yes all any each most many some""".split())

FIRST = set("""james john robert michael william david richard joseph thomas charles christopher daniel matthew anthony mark
donald steven paul andrew joshua kenneth kevin brian george timothy ronald edward jason jeffrey ryan jacob gary nicholas
eric jonathan stephen larry justin scott brandon benjamin samuel gregory alexander patrick frank raymond jack dennis jerry
tyler aaron jose adam nathan henry douglas zachary peter kyle walter ethan jeremy harold keith christian roger noah gerald
carl terry sean austin arthur lawrence jesse dylan bryan joe jordan billy bruce albert willie gabriel logan alan juan wayne
roy ralph randy eugene vincent russell elijah louis bobby philip johnny mary patricia jennifer linda elizabeth barbara susan
jessica sarah karen nancy lisa betty margaret sandra ashley kimberly emily donna michelle carol amanda dorothy melissa
deborah stephanie rebecca sharon laura cynthia kathleen amy angela shirley anna brenda pamela emma nicole helen samantha
katherine christine debra rachel carolyn janet catherine maria heather diane ruth julie olivia joyce virginia victoria
kelly lauren christina joan evelyn judith megan andrea cheryl hannah jacqueline martha gloria teresa ann sara madison
frances kathryn janice jean abigail alice julia judy sophia grace denise amber doris marilyn danielle beverly isabella
theresa diana natalie brittany charlotte marie kayla alexis lori mohammed muhammad mohamed ahmed ahmad ali omar hassan
hussein ibrahim yusuf khalid tariq imran farhan bilal usman raj rajesh rakesh anil sunil vijay amit sanjay rahul ravi
sandeep deepak vikram nirav jigar kiran mukesh suresh ramesh ashok manoj pradeep sachin nitin vivek arun anand priya neha
anjali pooja sneha divya kavita sunita meera sonia shweta rina nisha swati ritu seema aarti jyoti sheetal hetal minal
jenny jennie jenna eun jin min soo young sung hyun chul wei ming li xin jing yan lei hui ying jian chen lin tom tim tony
steve jim jimmy bob bill dan danny dave mike nick matt jeff jeffery jeffrey greg rick rich rob andy alex alexis luis carlos
jorge miguel pedro fernando ricardo eduardo javier mario sergio rafael roberto alberto oscar diego manuel angel victor
hector ramon raul ana carmen rosa sofia isabel lucia elena marta paula claudia patricia veronica monica yolanda leticia
ivan igor sergey vladimir dmitri oleg andrei yuri vasyl oksana olga natasha tatiana irina svetlana halina
colleen meghan paige leslie yaa subeena sura furrukh farrukh hidayatullah lance""".split())

PLAIN_SUFFIX = re.compile(r"['’]s$", re.I)


def is_junk(tok):
    parts = [p for p in re.split(r"[-'’]", tok.lower().strip(".,")) if p]
    return any(p in STOP or p in JUNK for p in parts)


def fix_order(toks):
    """'Mrozek John' -> 'John Mrozek' when the second word is a common first name and the first is not."""
    real = [t for t in toks if len(t.strip(".")) > 1]
    if len(real) == 2 and len(toks) == 2:
        a, b = toks[0].lower().strip(".,"), toks[1].lower().strip(".,")
        if b in FIRST and a not in FIRST:
            return [toks[1], toks[0]]
    return toks


def trim_name(raw, min_tokens=1):
    toks = []
    for t in raw.split():
        if PLAIN_SUFFIX.search(t):          # "Dr. Jeff's Uptown ..." -> the name ends at the possessive
            toks.append(PLAIN_SUFFIX.sub("", t))
            break
        toks.append(t)
    while toks and is_junk(toks[-1]):
        toks.pop()
    while toks and is_junk(toks[0]):
        toks.pop(0)
    if any(is_junk(t) for t in toks):
        return ""
    real = [t for t in toks if len(t.strip(".")) > 1]
    if len(real) < min_tokens or not real:
        return ""
    return tidy(" ".join(fix_order(toks)))


def tidy(name):
    return name.title() if name.isupper() else name


def last_of(name):
    toks = [t for t in name.split() if len(t.strip(".")) > 1]
    return toks[-1].strip(".,") if toks else ""


def from_title(title):
    t = title or ""
    m = P_DR.search(t)
    if m:
        n = trim_name(m.group(1))
        if n:
            return n, last_of(n), "high"
    for m in P_CRED.finditer(t):
        n = trim_name(m.group(1), 2)
        if n:
            return n, last_of(n), ("high" if m.group(2) == "," else "medium")
    return "", "", ""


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


def page_text(htm):
    htm = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", htm, flags=re.S | re.I)
    htm = re.sub(r"<[^>]+>", " ", htm)
    return re.sub(r"\s+", " ", html.unescape(htm))


def site_pages(site):
    if not site.startswith("http"):
        site = "https://" + site
    host = re.sub(r"^www\.", "", urlparse(site).netloc.lower())
    home = fetch(site)
    if not home and site.startswith("https://"):
        home = fetch("http://" + site[len("https://"):])
    if not home:
        return []
    pages = [home]
    urls = []
    for href in re.findall(r'href=["\']([^"\'#]+)["\']', home, re.I):
        u = urljoin(site, href)
        n = re.sub(r"^www\.", "", urlparse(u).netloc.lower())
        if n == host and any(w in u.lower() for w in LINK_WORDS):
            urls.append(u)
    urls += [urljoin(site, p) for p in FIXED]
    seen = {site, site + "/"}
    for u in urls:
        if u in seen:
            continue
        seen.add(u)
        if len(pages) >= 4:
            break
        h = fetch(u)
        if h:
            pages.append(h)
    return pages


def from_website(site):
    pages = site_pages(site)
    if not pages:
        return None
    cand = defaultdict(list)   # last name -> list of full-name variants
    owner_last = set()
    for htm in pages:
        text = page_text(htm)
        for pat in (P_DR, P_CRED):
            for m in pat.finditer(text):
                n = trim_name(m.group(1), 2 if pat is P_CRED else 1)
                if not n:
                    continue
                last = last_of(n)
                if len(last) < 2:
                    continue
                cand[last.lower()].append(n)
                ctx = text[max(0, m.start() - 150): m.end() + 150]
                if OWNER.search(ctx):
                    owner_last.add(last.lower())
    if not cand:
        return None
    firsts = {}
    for last, vs in cand.items():
        for v in vs:
            t = v.split()
            if len(t) >= 2:
                firsts.setdefault(t[0].lower(), last)
    for last in list(cand):
        tgt = firsts.get(last)
        if tgt and tgt != last and all(len(v.split()) == 1 for v in cand[last]):
            cand[tgt] += cand.pop(last)
            if last in owner_last:
                owner_last.add(tgt)
    ranked = sorted(cand.items(), key=lambda kv: (kv[0] in owner_last, len(kv[1])), reverse=True)
    top_last, variants = ranked[0]
    full = max(variants, key=lambda v: (len(v.split()), variants.count(v)))
    others = []
    for k, v in ranked[1:]:
        best = max(v, key=lambda x: len(x.split()))
        if len(best.split()) >= 2 or len(v) >= 2:
            others.append(best)
        if len(others) == 2:
            break
    if top_last in owner_last:
        conf, note = "high", "website calls this person owner/founder"
    elif len(variants) >= 2:
        conf, note = "medium", f"named {len(variants)} times on the website"
    else:
        conf, note = "low", "named once on the website"
    return full, last_of(full), conf, note, ";".join(others)


def digits(s):
    return re.sub(r"\D", "", s or "")[-10:]


def parse_address(addr):
    m = re.search(r",\s*([^,]+),\s*([A-Z]{2})\s+(\d{5})", addr or "")
    if not m:
        return "", "", ""
    return m.group(1).strip(), m.group(2), m.group(3)


def npi_search(**params):
    params["version"] = "2.1"
    for attempt in range(3):
        try:
            r = requests.get(NPI_URL, params=params, timeout=20)
            if r.status_code == 200:
                return r.json().get("results") or []
        except Exception:
            pass
        time.sleep(1 + attempt)
    return []


def name_prefixes(title):
    t = re.sub(r"[^\w\s&'-]", " ", title or "")
    words = [w for w in t.split() if w.lower() not in ("the",)]
    out = []
    for n in (3, 2):
        if len(words) >= n:
            p = " ".join(words[:n]) + "*"
            if p not in out:
                out.append(p)
    return out


def match_result(res, phone10, zip5, street_no):
    best = None
    for a in res.get("addresses", []):
        if phone10 and digits(a.get("telephone_number")) == phone10:
            return "phone"
        a1 = (a.get("address_1") or "").strip()
        if zip5 and (a.get("postal_code") or "")[:5] == zip5 and street_no and a1.split(" ")[0] == street_no:
            best = "address"
    return best


def from_npi(row):
    city, state, zip5 = parse_address(row.get("address", ""))
    if not state:
        return None
    phone10 = digits(row.get("phone"))
    street_no = (row.get("address", "").split(" ") or [""])[0]
    for prefix in name_prefixes(row.get("title", "")):
        results = npi_search(enumeration_type="NPI-2", organization_name=prefix, state=state, city=city, limit=20)
        time.sleep(0.3)
        for res in results:
            how = match_result(res, phone10, zip5, street_no)
            if not how:
                continue
            b = {k.lower(): v for k, v in (res.get("basic") or {}).items()}
            first = (b.get("authorized_official_first_name") or "").strip()
            last = (b.get("authorized_official_last_name") or "").strip()
            title = (b.get("authorized_official_title_or_position") or b.get("authorized_official_title") or "").strip()
            cred = (b.get("authorized_official_credential") or "").strip()
            if not (first and last):
                continue
            name = f"{first} {last}".title()
            if STAFF_TITLE.search(title) and not re.search(r"dds|dmd|owner|president", title + " " + cred, re.I):
                conf = "low"
            elif OWNER_TITLE.search(title + " " + cred):
                conf = "high" if how == "phone" else "medium"
            else:
                conf = "medium" if how == "phone" else "low"
            note = f"NPI registry authorized official ({title.title() or 'no title'}), matched by {how}"
            dentist = bool(re.search(r"d\.?d\.?s|d\.?m\.?d", cred, re.I))
            return name, last.title(), conf, note, dentist
    return None


def enrich(rows, use_web=True, use_npi=True):
    for r in rows:
        for c in OUT_COLS:
            r[c] = ""
    # 1) title
    for r in rows:
        n, last, conf = from_title(r.get("title", ""))
        if n:
            r.update(doctor_name=n, doctor_last=last, salutation=f"Dr. {last}", name_source="title",
                     name_confidence=conf, name_note="name taken from the clinic name")
    print(f"  from clinic title: {sum(1 for r in rows if r['name_source'] == 'title')}", flush=True)

    # 2) website
    if use_web:
        need = [r for r in rows if not r["doctor_name"] and r.get("website", "").strip()]
        sites = sorted({r["website"].strip() for r in need})
        with ThreadPoolExecutor(max_workers=10) as ex:
            found = dict(zip(sites, ex.map(lambda s: _safe(from_website, s), sites)))
        for r in need:
            f = found.get(r["website"].strip())
            if f:
                full, last, conf, note, others = f
                r.update(doctor_name=full, doctor_last=last, salutation=f"Dr. {last}", name_source="website",
                         name_confidence=conf, name_note=note, other_doctors=others)
        print(f"  from website: {sum(1 for r in rows if r['name_source'] == 'website')}", flush=True)

    # 3) NPI
    if use_npi:
        need = [r for r in rows if not r["doctor_name"]]
        with ThreadPoolExecutor(max_workers=3) as ex:
            found = list(ex.map(lambda r: _safe(from_npi, r), need))
        for r, f in zip(need, found):
            if f:
                name, last, conf, note, dentist = f
                r.update(doctor_name=name, doctor_last=last, salutation=(f"Dr. {last}" if dentist else ""),
                         name_source="npi", name_confidence=conf, name_note=note)
        print(f"  from NPI registry: {sum(1 for r in rows if r['name_source'] == 'npi')}", flush=True)
    for r in rows:
        if r["name_confidence"] == "low":
            r["salutation"] = ""
    return rows


def _safe(fn, arg):
    try:
        return fn(arg)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("infile")
    ap.add_argument("outfile")
    ap.add_argument("--sample", type=int, default=0, help="only process N random rows (for testing)")
    ap.add_argument("--no-web", action="store_true")
    ap.add_argument("--no-npi", action="store_true")
    a = ap.parse_args()
    with open(a.infile, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if a.sample and a.sample < len(rows):
        random.seed(1)
        rows = random.sample(rows, a.sample)
    print(f"Rows: {len(rows)}", flush=True)
    rows = enrich(rows, use_web=not a.no_web, use_npi=not a.no_npi)

    named = [r for r in rows if r["doctor_name"]]
    print(f"\nWith a name: {len(named)} of {len(rows)}")
    print("By source:    ", dict(Counter(r["name_source"] for r in named)))
    print("By confidence:", dict(Counter(r["name_confidence"] for r in named)))
    cols = [k for k in rows[0].keys() if k not in OUT_COLS] + OUT_COLS
    with open(a.outfile, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print("Saved:", a.outfile)


if __name__ == "__main__":
    main()
