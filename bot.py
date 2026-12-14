"""Börsbot – skickar ett dagligt nyhetsbrev med marknadsanalys strax före 09:00.

Flöde:
1. Avgör om Stockholmsbörsen har öppet idag (helgdag/helg => geopolitiskt brev).
2. Hämtar hårda siffror (index, råvaror, valutor) från Yahoo Finance.
3. Låter Claude söka nyheter på webben och skriva analysen, inklusive
   ett eget avsnitt för aktierna i bevakning.txt.
4. Skickar brevet som HTML-mejl via SMTP.
"""

import datetime as dt
import os
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import anthropic
import markdown
from dateutil.easter import easter

TZ = ZoneInfo("Europe/Stockholm")
MODEL = "claude-opus-5-5"

# ---------------------------------------------------------------------------
# Kalender
# ---------------------------------------------------------------------------


def stockholm_holidays(year: int) -> dict[dt.date, str]:
    """Dagar då Nasdaq Stockholm håller stängt (utöver helger)."""
    e = easter(year)
    midsommarafton = next(
        dt.date(year, 6, d) for d in range(19, 26) if dt.date(year, 6, d).weekday() == 4
    )
    return {
        dt.date(year, 1, 1): "Nyårsdagen",
        dt.date(year, 1, 6): "Trettondedag jul",
        e - dt.timedelta(days=2): "Långfredagen",
        e + dt.timedelta(days=1): "Annandag påsk",
        dt.date(year, 5, 1): "Första maj",
        e + dt.timedelta(days=39): "Kristi himmelsfärdsdag",
        dt.date(year, 6, 6): "Sveriges nationaldag",
        midsommarafton: "Midsommarafton",
        dt.date(year, 12, 24): "Julafton",
        dt.date(year, 12, 25): "Juldagen",
        dt.date(year, 12, 26): "Annandag jul",
        dt.date(year, 12, 31): "Nyårsafton",
    }


def closed_reason(day: dt.date) -> str | None:
    if day.weekday() == 5:
        return "lördag"
    if day.weekday() == 6:
        return "söndag"
    return stockholm_holidays(day.year).get(day)


def third_friday(year: int, month: int) -> dt.date:
    first = dt.date(year, month, 1)
    first_friday = first + dt.timedelta(days=(4 - first.weekday()) % 7)
    return first_friday + dt.timedelta(weeks=2)


def expiry_note(day: dt.date) -> str:
    """Beskriver var vi befinner oss i förhållande till derivatlösen (3:e fredagen)."""
    expiry = third_friday(day.year, day.month)
    if day > expiry:
        y, m = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
        expiry = third_friday(y, m)
    quad = expiry.month in (3, 6, 9, 12)
    kind = "kvartalslösen ('triple/quad witching' i USA)" if quad else "månadslösen"
    days = (expiry - day).days
    if days == 0:
        return f"IDAG är det {kind} för index- och aktiederivat (Stockholm och USA)."
    return f"Nästa derivatlösen är {expiry.isoformat()} ({kind}), om {days} dagar."


# ---------------------------------------------------------------------------
# Marknadsdata
# ---------------------------------------------------------------------------

TICKERS = {
    "USA": {
        "S&P 500": "^GSPC",
        "Dow Jones": "^DJI",
        "Nasdaq Composite": "^IXIC",
        "VIX (rädsloindex)": "^VIX",
        "S&P 500-terminen": "ES=F",
        "Nasdaq 100-terminen": "NQ=F",
    },
    "Asien": {
        "Nikkei 225 (Japan)": "^N225",
        "Hang Seng (Hongkong)": "^HSI",
        "Shanghai Composite (Kina)": "000001.SS",
        "KOSPI (Sydkorea)": "^KS11",
        "ASX 200 (Australien)": "^AXJO",
        "Sensex (Indien)": "^BSESN",
    },
    "Europa/Sverige": {
        "OMXS30": "^OMX",
        "Euro Stoxx 50": "^STOXX50E",
        "DAX": "^GDAXI",
    },
    "Råvaror": {
        "Brentolja": "BZ=F",
        "WTI-olja": "CL=F",
        "Guld": "GC=F",
        "Silver": "SI=F",
        "Koppar": "HG=F",
        "Naturgas (USA)": "NG=F",
    },
    "Valutor": {
        "EUR/SEK": "EURSEK=X",
        "USD/SEK": "USDSEK=X",
        "EUR/USD": "EURUSD=X",
    },
    "Räntor": {
        "USA 10-årsränta": "^TNX",
    },
}


def fetch_market_data() -> str:
    """Hämtar senaste stängning och förändring. Fel hanteras så att boten ändå kan köra."""
    try:
        import yfinance as yf
    except ImportError:
        return "(yfinance saknas – inga siffror hämtade, använd webbsökning.)"

    lines = []
    for group, tickers in TICKERS.items():
        lines.append(f"\n### {group}")
        for name, symbol in tickers.items():
            try:
                hist = yf.Ticker(symbol).history(period="7d", interval="1d")["Close"].dropna()
                if len(hist) < 2:
                    raise ValueError("för lite data")
                last, prev = hist.iloc[-1], hist.iloc[-2]
                pct = (last / prev - 1) * 100
                date = hist.index[-1].date().isoformat()
                lines.append(f"- {name}: {last:,.2f} ({pct:+.2f} %) – senaste notering {date}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"- {name}: kunde inte hämtas ({exc.__class__.__name__})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Bevakade aktier
# ---------------------------------------------------------------------------

WATCHLIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bevakning.txt")


def load_watchlist() -> list[tuple[str, str | None]]:
    """Läser bevakning.txt: en aktie per rad, 'Namn' eller 'Namn | SYMBOL'."""
    if not os.path.exists(WATCHLIST_FILE):
        return []
    stocks = []
    with open(WATCHLIST_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, _, symbol = (part.strip() for part in line.partition("|"))
            stocks.append((name, symbol or None))
    return stocks


def fetch_stock_data(stocks: list[tuple[str, str | None]]) -> str:
    try:
        import yfinance as yf
    except ImportError:
        yf = None

    lines = []
    for name, symbol in stocks:
        if not symbol or yf is None:
            lines.append(f"- {name}: ingen symbol angiven – sök upp kursen själv.")
            continue
        try:
            hist = yf.Ticker(symbol).history(period="1mo", interval="1d")["Close"].dropna()
            last, prev, first = hist.iloc[-1], hist.iloc[-2], hist.iloc[0]
            lines.append(
                f"- {name} ({symbol}): {last:,.2f}, {(last / prev - 1) * 100:+.2f} % senaste dagen, "
                f"{(last / first - 1) * 100:+.2f} % senaste månaden "
                f"(senaste notering {hist.index[-1].date().isoformat()})"
            )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"- {name} ({symbol}): kurs kunde inte hämtas ({exc.__class__.__name__})")
    return "\n".join(lines)


WATCHLIST_TASK = """

---

**Mina bevakade aktier.** Lägg till ett eget avsnitt **"Dina aktier"** direkt efter \
sammanfattningen. Gör ett underavsnitt per aktie nedan och ta med allt du kan hitta som \
kan få just den aktien att röra sig uppåt eller nedåt {when}:

- Bolagsspecifikt: rapporter (idag eller nära förestående, utfall mot förväntningar), \
vinstvarningar, pressmeddelanden, order, förvärv, ledningsbyten, insiderköp/-sälj, \
återköp, utdelning/x-dag, stämma, rättsprocesser.
- Analytiker: riktkurser och rekommendationsändringar.
- Omvärld: hur konkurrenter och sektorn (även utländska jämförbara bolag) gick igår, \
råvaror, valutor och räntor som påverkar bolaget, tullar, sanktioner, politik och \
geopolitik som berör bolagets marknader.
- Handel och flöden: blankning, ovanliga volymer, optioner/lösen, indexändringar.

Avsluta varje underavsnitt med en rad: **Bedömning:** uppsida / nedsida / neutral för \
dagen, med en kort motivering (en bedömning, inte ett råd). Om du inte hittar något nytt \
om en aktie, skriv det kort.

Aktier och färska kurser:
{stock_data}"""


# ---------------------------------------------------------------------------
# Prompter
# ---------------------------------------------------------------------------

SYSTEM = """Du är en erfaren svensk marknadsstrateg som skriver ett morgonbrev till en privat \
investerare som handlar på Stockholmsbörsen. Skriv på svenska, sakligt och konkret, med \
siffror och källhänvisningar där det går. Använd webbsökning för att hitta de senaste \
nyheterna – lita inte på ditt eget minne för aktuella händelser. Ange alltid om uppgifter \
är osäkra eller om du inte hittat något. Detta är information, inte investeringsrådgivning.

Ditt slutliga svar ska ENDAST vara själva nyhetsbrevet i Markdown (rubriker, punktlistor, \
gärna en tabell för siffror). Ingen inledande kommentar om hur du har sökt."""

TRADING_TASK = """Idag är det {weekday} {today}. Stockholmsbörsen öppnar 09:00.

Här är färska siffror från Yahoo Finance (förändring mot föregående stängning). \
Komplettera med webbsökning om något saknas eller verkar fel:
{market_data}

Derivatkalender: {expiry}

Skriv dagens nyhetsbrev med följande avsnitt:

1. **Sammanfattning** – 3–5 punkter med det viktigaste inför börsdagen och en samlad \
bedömning av stämningen (positiv/neutral/negativ) för öppningen i Stockholm.
2. **Wall Street** – hur stängde New York-börsen senaste handelsdagen, upp eller ner? \
Vad drev rörelsen (sektorer, enskilda bolag, rapporter)? Hur ligger terminerna nu?
3. **Asien idag** – hur har Japan, Kina, Hongkong, Sydkorea m.fl. gått idag och varför?
4. **Makro** – de största makronyheterna i USA, Europa och Sverige: räntebesked \
(Fed, ECB, Riksbanken), inflation (KPI/KPIF/PCE), arbetsmarknad, BNP, PMI. Ta både \
utfall sedan igår och vad som publiceras idag (med klockslag, svensk tid).
5. **OMXS30-bolagen** – rapporter, vinstvarningar, riktkursändringar och andra nyheter \
för de stora bolagen (t.ex. Atlas Copco, Investor, Volvo, Ericsson, ABB, AstraZeneca, \
Hexagon, SEB, Swedbank, Handelsbanken, Nordea, H&M, Sandvik, Essity, Evolution, Saab, \
Assa Abloy, Epiroc, SKF, Alfa Laval, Telia, Boliden, SCA m.fl.). Lista också vilka \
som rapporterar idag och de närmaste dagarna.
6. **Råvaror** – olja, guld, silver, koppar, gas m.m.: upp eller ner, och varför? \
Koppla till berörda svenska bolag (t.ex. Boliden, SSAB, Lundin-bolagen).
7. **Kronan** – är kronan stark eller svag mot euron och dollarn idag? Trend och orsak.
8. **Geopolitik och stämning** – krig, tullar, sanktioner, val och politiska besked \
som kan påverka börsdagen.
9. **Flöden och teknik** – stora fondflöden, indexombalanseringar, derivatlösen, \
återköp, blankning och risk för algoritmdrivna rörelser idag.
10. **Att bevaka idag** – kort kalender med tider för dagens viktigaste händelser."""

CLOSED_TASK = """Idag är det {weekday} {today} och Stockholmsbörsen håller stängt \
({reason}).

Senaste kända siffror från Yahoo Finance:
{market_data}

Derivatkalender: {expiry}

Skriv ett kortare nyhetsbrev med fokus på det **geopolitiska läget**:

1. **Sammanfattning** – det viktigaste just nu i 3–5 punkter.
2. **Geopolitik** – krig och konflikter, tullar och handelspolitik, sanktioner, val och \
viktiga politiska besked i USA, Europa, Sverige, Kina och Mellanöstern. Vad har hänt \
senaste dygnet och vad kan det betyda för marknaderna?
3. **Övriga marknader** – handlas andra börser idag (t.ex. USA eller Asien)? Hur går det?
4. **Inför nästa handelsdag** – vad ska man ha koll på när Stockholmsbörsen öppnar igen \
(makrosiffror, räntebesked, rapporter)?"""


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------


def write_newsletter(task: str) -> str:
    client = anthropic.Anthropic()
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 30 + 8 * len(load_watchlist())}
    ]
    messages = [{"role": "user", "content": task}]

    for _ in range(6):  # pause_turn kan inträffa vid många sökningar
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=64000,
            system=SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            tools=tools,
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            response = stream.get_final_message()

        if response.stop_reason == "pause_turn":
            messages = [
                {"role": "user", "content": task},
                {"role": "assistant", "content": response.content},
            ]
            continue
        if response.stop_reason == "refusal":
            raise RuntimeError("Modellen avböjde att skriva nyhetsbrevet.")
        break

    # Ta bara med texten efter sista sökresultatet, så att mellankommentarer försvinner.
    blocks = response.content
    last_tool = max(
        (i for i, b in enumerate(blocks) if b.type.endswith("tool_result")), default=-1
    )
    text = "".join(b.text for b in blocks[last_tool + 1 :] if b.type == "text").strip()
    if not text:
        text = "".join(b.text for b in blocks if b.type == "text").strip()
    if not text:
        raise RuntimeError(f"Tomt svar (stop_reason={response.stop_reason}).")
    return text


# ---------------------------------------------------------------------------
# Mejl
# ---------------------------------------------------------------------------

HTML_TEMPLATE = """<html><body style="font-family:Arial,Helvetica,sans-serif;max-width:760px;\
margin:auto;line-height:1.5;color:#222">
<style>table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px}}\
th{{background:#f2f2f2}}h2{{border-bottom:2px solid #1a4d8f;color:#1a4d8f}}</style>
{body}
<hr><p style="font-size:12px;color:#777">Genererat automatiskt med Claude. \
Informationen kan innehålla fel och är inte investeringsrådgivning.</p>
</body></html>"""


def send_email(subject: str, body_md: str) -> None:
    html = HTML_TEMPLATE.format(
        body=markdown.markdown(body_md, extensions=["tables", "sane_lists"])
    )
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = os.environ.get("MAIL_FROM", os.environ["SMTP_USER"])
    msg["To"] = os.environ["MAIL_TO"]
    msg.attach(MIMEText(body_md, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=60) as smtp:
        smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

WEEKDAYS = ["måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag"]


def right_cron_slot(now: dt.datetime) -> bool:
    """GitHub Actions kör i UTC. Workflowen har två tider (sommar-/vintertid);
    kör bara den som motsvarar ca 08:15 svensk tid idag."""
    schedule = os.environ.get("CRON_SCHEDULE", "").split()
    if len(schedule) < 2:  # manuell körning
        return True
    offset_hours = int(now.utcoffset().total_seconds() // 3600)
    return int(schedule[1]) == 8 - offset_hours


def main() -> None:
    now = dt.datetime.now(TZ)
    if not right_cron_slot(now):
        print("Fel tidszonsslot för idag – hoppar över.")
        return

    today = now.date()
    reason = closed_reason(today)
    fmt = dict(
        weekday=WEEKDAYS[today.weekday()],
        today=today.isoformat(),
        market_data=fetch_market_data(),
        expiry=expiry_note(today),
        reason=reason,
    )

    if reason:
        task, subject = CLOSED_TASK.format(**fmt), f"🌍 Geopolitiskt läge {today} (börsen stängd)"
    else:
        task, subject = TRADING_TASK.format(**fmt), f"📈 Morgonbrev börsen {today}"

    stocks = load_watchlist()
    if stocks:
        task += WATCHLIST_TASK.format(
            when="vid nästa handelsdag" if reason else "idag",
            stock_data=fetch_stock_data(stocks),
        )

    newsletter = write_newsletter(task)

    if "--dry-run" in sys.argv:
        print(subject, "\n\n", newsletter)
        return
    send_email(subject, newsletter)
    print(f"Skickat: {subject}")


if __name__ == "__main__":
    main()
