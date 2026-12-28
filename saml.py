"""Samler ladestandernes åbne priser i én fil pr. dansk døgn: v1/ÅÅÅÅ-MM-DD.json

Brug: python3 saml.py <mappe med dagsfiler>
Kræver MONTA_CLIENT_ID og MONTA_CLIENT_SECRET i miljøet. De skrives aldrig ud.

Filen: {"v": 1, "from": sek, "updated": sek, "ops": [selskab], "s": [[bredde, længde, selskab, nabo, ac, dc, navn]]}
nabo = 1, når et andet selskab har standere inden for 200 m. ac/dc = [[minut på døgnet, kr./kWh inkl. moms]], ét punkt pr. prisskift.
navn = stedets navn eller adresse, tomt når det ikke kendes.
"""
import collections, datetime, gzip, json, math, os, pathlib, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
MONTA = "https://public-api.monta.com/api/v1/"
SPIRII = "https://api.spirii.com/v2/afir/energy-infrastructure-tables?countryIsos=DK&cpoId="
SPIRII_IDS = [1, 4, 7, 8, 10, 16, 20, 25, 36, 37, 44, 47, 50, 56, 57, 59, 83, 84, 90]
NEIGHBOUR, KEEP_DAYS, CARRY = 200, 100, 3 * 3600


def request(url, body=None, token=None, pause=0):
    """Venter og prøver igen, når serveren beder om ro."""
    for wait in (pause, 60, 90, 120):
        time.sleep(wait)
        head = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "charging-price-reader"}
        if token: head["Authorization"] = "Bearer " + token
        try:
            with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body else None, head), timeout=60) as answer:
                data = answer.read()
            return json.loads(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500: raise RuntimeError(f"HTTP {error.code} fra {url.split('?')[0]}") from None
        except (urllib.error.URLError, TimeoutError):
            pass
    raise RuntimeError(f"Intet svar fra {url.split('?')[0]}")


def text(node):
    return ((node or {}).get("values") or [{}])[0].get("value") or ""


def company(site):
    return text(((site.get("operator") or {}).get("afacAnOrganisation") or {}).get("name")).strip()


def title(site):
    """Stedets navn, ellers vejen."""
    where = site.get("locationReference") or {}
    where = ((where.get("locPointLocation") or where.get("locAreaLocation") or {}).get("locLocationExtensionG") or {}).get("FacilityLocation") or {}
    lines = [text(x.get("text")) for x in (where.get("address") or {}).get("addressLine") or []]
    return " ".join((text(site.get("name")) or next(filter(None, lines), "")).split())[:60]


def with_tax(price):
    rate = price.get("taxRate") or 0.25
    return price["value"] if price.get("taxIncluded") is not False else price["value"] * (1 + (rate / 100 if rate > 1 else rate))


def price_at(prices, now):
    """Prisen pr. kWh nu: et tidsrum for i dag, så et dagligt tidsrum, så prisen uden tidsrum."""
    clock, day, best = now.strftime("%H:%M"), now.date().isoformat(), {}
    for price in prices:
        if (price.get("priceType") or {}).get("value") != "pricePerKWh": continue
        period = price.get("overallPeriod") or price.get("timeBasedApplicability")
        if not period: best.setdefault(0, with_tax(price)); continue
        windows = [w for v in period.get("validPeriod") or [] for w in v.get("recurringTimePeriodOfDay") or []]
        def inside(w):
            a, b = w["startTimeOfPeriod"][:5], w["endTimeOfPeriod"][:5]
            return a <= clock < b if a < b else clock >= a or clock < b
        if not any(inside(w) for w in windows): continue
        if not period.get("overallEndTime"): best.setdefault(1, with_tax(price))
        elif str(period.get("overallStartTime"))[:10] == day: best[2] = with_tax(price)
    return round(best[max(best)], 2) if best else None


def monta_sites(pages, statuses, now):
    status = {s["evseId"]: s for s in statuses}
    for page in pages:
        table = page["energyInfrastructureTable"]
        for site in (s for t in (table if isinstance(table, list) else [table]) for s in t.get("energyInfrastructureSite") or []):
            spot = site["locationReference"]["locPointLocation"]["pointByCoordinates"]["pointCoordinates"]
            points = []
            for point in (p for st in site["energyInfrastructureStation"] for p in st["refillPoint"]):
                known = status.get(point["externalIdentifier"][0]["identifier"]) or {}
                rates = [p for r in known.get("energyRateUpdate") or [] for p in r.get("energyPrice") or []]
                points.append((point["currentType"]["value"] == "dc", price_at(rates, now)))
            yield company(site), spot["latitude"], spot["longitude"], points, title(site)


def spirii_sites(answer, now):
    body = answer.get("payload") or answer["messageContainer"]["payload"][0]
    for site in (s for t in body["aegiEnergyInfrastructureTablePublication"]["energyInfrastructureTable"] for s in t.get("energyInfrastructureSite") or []):
        spot = ((site.get("locationReference") or {}).get("locAreaLocation") or {}).get("coordinatesForDisplay")
        if not spot: continue
        points = []
        for point in (p.get("aegiElectricChargingPoint") for st in site.get("energyInfrastructureStation") or [] for p in st.get("refillPoint") or []):
            if not point: continue
            rates = [p for e in point.get("electricEnergy") or [] for r in e.get("energyRate") or [] for p in r.get("energyPrice") or []]
            points.append(((point.get("currentType") or {}).get("value") == "dc", price_at(rates, now)))
        yield company(site), spot["latitude"], spot["longitude"], points, title(site)


def titles(sites):
    """Navnet på hvert sted. Er der flere navne på samme punkt, vinder det korteste."""
    found = {}
    for name, lat, lon, _, called in sites:
        place = name, round(lat, 5), round(lon, 5)
        if called and (place not in found or (len(called), called) < (len(found[place]), found[place])): found[place] = called
    return found


def merge(sites):
    """Ét sted pr. selskab og punkt. Er standerne uenige om prisen, står den ikke der."""
    places = collections.defaultdict(lambda: ([], []))
    for name, lat, lon, points, _ in sites:
        if not name or not (54.4 < lat < 57.9 and 7.9 < lon < 15.4): continue
        for is_fast, price in points: places[name, round(lat, 5), round(lon, 5)][is_fast].append(price)
    def one(prices):
        known = {p for p in prices if p}
        return known.pop() if len(known) == 1 else None
    return {place: (one(ac), one(dc)) for place, (ac, dc) in places.items()}


def brand(name):
    return name.lower().replace("/", " ").split(" ")[0]


def neighbours(places, others):
    """Steder, hvor et andet selskab også har standere tæt på. En stander uden navn på kortet er ofte den samme."""
    cells = collections.defaultdict(list)
    def cell(lat, lon): return int(lat * 400), int(lon * 200)
    for name, lat, lon in [*places, *others]: cells[cell(lat, lon)].append((brand(name) if name else "", lat, lon))
    flagged = set()
    for place in places:
        name, lat, lon = place; row, column = cell(lat, lon)
        for other, a, b in (x for i in (-1, 0, 1) for j in (-1, 0, 1) for x in cells[row + i, column + j]):
            away = math.hypot((a - lat) * 111200, (b - lon) * 111200 * math.cos(math.radians(lat)))
            if away <= NEIGHBOUR and other != brand(name) and (other or away > 60): flagged.add(place); break
    return flagged


def day_file(prices, flagged, now, old, previous, called={}):
    """`old` er dagens fil fra før, `previous` gårsdagens."""
    stamp, minute = int(now.timestamp()), now.hour * 60 + now.minute
    def rows(file):
        return {(file["ops"][r[2]], r[0], r[1]): r for r in file["s"]} if file else {}
    before, carried = rows(old), {}
    if not old and previous and stamp - previous["updated"] <= CARRY: carried = rows(previous)
    names = sorted({p[0] for p in [*prices, *before]}); index = {n: i for i, n in enumerate(names)}
    result = []
    # Et sted, der ikke svarede denne gang, beholder det, der stod.
    for place in sorted({*prices, *before}):
        lines = []
        for kind in (0, 1):
            line = [list(x) for x in before[place][4 + kind]] if place in before else []
            if place in carried and carried[place][4 + kind]: line = [[0, carried[place][4 + kind][-1][1]]]
            price = prices.get(place, (None, None))[kind]
            if price and (not line or line[-1][1] != price): line.append([minute, price])
            lines.append(line)
        flag = int(place in flagged) if place in prices else before[place][3]
        known = before[place][6] if place in before and len(before[place]) > 6 else ""
        result.append([place[1], place[2], index[place[0]], flag, *lines, called.get(place) or known])
    start = old["from"] if old else previous["updated"] if carried else stamp
    return {"v": 1, "from": start, "updated": stamp, "ops": names, "s": result}


def fetch_monta(now):
    token = request(MONTA + "auth/token", {"clientId": os.environ["MONTA_CLIENT_ID"], "clientSecret": os.environ["MONTA_CLIENT_SECRET"]})["accessToken"]
    pages, seen = [], 0
    while not pages or seen < pages[-1]["meta"]["total"] and len(pages) < 20:
        pages.append(request(MONTA + f"afir/charge-points?country=DK&perPage=1000&page={len(pages) + 1}", token=token, pause=8)); seen += 1000
    statuses, cursor = [], None
    for _ in range(40):
        answer = request(MONTA + "afir/charge-points/status?country=DK&perPage=1000" + ("&cursor=" + urllib.parse.quote(cursor) if cursor else ""), token=token, pause=8)
        statuses += answer["electricChargingPointStatus"]; cursor = answer.get("cursor")
        if not answer.get("hasMore"): break
    return list(monta_sites(pages, statuses, now))


def main(folder):
    now, sites, failed = datetime.datetime.now(ZoneInfo("Europe/Copenhagen")), [], []
    for name, fetch in [("Monta", lambda: fetch_monta(now))] + [(f"Spirii {i}", lambda i=i: list(spirii_sites(request(SPIRII + str(i), pause=1), now))) for i in SPIRII_IDS]:
        try: sites += fetch()
        except Exception as error: failed.append(name); print(f"{name}: {type(error).__name__} {error}")
    if not sites: sys.exit("Ingen kilder svarede")
    prices = merge(sites)
    flagged = neighbours(prices, [tuple(x) for x in json.loads((HERE / "andre-standere.json").read_text())["s"]])
    folder = pathlib.Path(folder) / "v1"; folder.mkdir(parents=True, exist_ok=True)
    def read(day):
        path = folder / f"{day}.json"
        return json.loads(path.read_text()) if path.exists() else None
    today = now.date()
    file = day_file(prices, flagged, now, read(today), read(today - datetime.timedelta(days=1)), titles(sites))
    (folder / f"{today}.json").write_text(json.dumps(file, ensure_ascii=False, separators=(",", ":")))
    for path in folder.glob("????-??-??.json"):
        if path.stem < str(today - datetime.timedelta(days=KEEP_DAYS)): path.unlink()
    print(f"{today}: {len(file['s'])} steder, {sum(bool(r[4] or r[5]) for r in file['s'])} med pris, {len(flagged)} med nabo. Svarede ikke: {failed or 'ingen'}")
    if "Monta" in failed: sys.exit(1)


if __name__ == "__main__": main(sys.argv[1])
