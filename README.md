# Börsbot – dagligt morgonbrev

Skickar ett nyhetsbrev med marknadsanalys till din mejl ca 08:15–08:30 varje dag.

- **Handelsdagar:** Wall Street, Asien, makro (USA/Europa/Sverige), OMXS30-bolag, råvaror,
  kronan mot EUR/USD, geopolitik, fondflöden/derivatlösen/algoritmhandel och en dagskalender.
- **Börsfria dagar** (helger + Stockholmsbörsens helgdagar): ett kortare brev om det geopolitiska läget.

Siffror hämtas från Yahoo Finance. Claude (med webbsökning) söker upp nyheterna och skriver analysen.

## Kom igång (GitHub Actions, gratis)

1. Skapa ett **privat** repo på GitHub och ladda upp alla filer i den här mappen.
2. Skaffa en API-nyckel på https://console.anthropic.com.
3. Skaffa ett konto att skicka mejl ifrån. Enklast är **Gmail med app-lösenord**
   (Google-konto → Säkerhet → Tvåstegsverifiering → App-lösenord).
   Outlook.com/Hotmail tillåter inte längre vanlig SMTP-inloggning, men det går bra att
   *ta emot* brevet där.
4. I repot: **Settings → Secrets and variables → Actions → New repository secret**. Lägg till:

   | Secret | Exempel |
   |---|---|
   | `ANTHROPIC_API_KEY` | `sk-ant-...` |
   | `SMTP_HOST` | `smtp.gmail.com` |
   | `SMTP_PORT` | `587` |
   | `SMTP_USER` | `din.avsandare@gmail.com` |
   | `SMTP_PASSWORD` | app-lösenordet |
   | `MAIL_TO` | adressen som ska få brevet |

5. Testa: **Actions → Morgonbrev → Run workflow**. Efter några minuter ska brevet komma.

Sedan körs boten automatiskt varje morgon kl 08:15 svensk tid, även under sommartid.
GitHub kan ibland starta schemalagda jobb 5–15 minuter sent, men brevet hinner normalt fram före 09:00.

## Bevaka egna aktier

Öppna `bevakning.txt` (går att redigera direkt på GitHub med pennikonen) och skriv en aktie per rad:

```
Volvo B | VOLV-B.ST
Ericsson B | ERIC-B.ST
Nvidia | NVDA
```

Symbolen efter `|` är valfri men ger exakta kurssiffror (hitta den på finance.yahoo.com;
svenska aktier slutar på `.ST`). Rader som börjar med `#` ignoreras.

Varje morgon får du då ett avsnitt **"Dina aktier"** med allt boten hittar som kan röra
respektive aktie uppåt eller nedåt idag: rapporter, pressmeddelanden, riktkursändringar,
insideraffärer, utdelning, hur konkurrenter och sektorn gick, råvaror/valutor, tullar och
geopolitik som berör bolaget, blankning och flöden – samt en kort bedömning
(uppsida/nedsida/neutral). Fler aktier = fler sökningar = något högre kostnad per brev.

## Köra lokalt

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
python bot.py --dry-run      # skriver ut brevet i terminalen i stället för att mejla
```

## Anpassa

- **Innehåll:** ändra `TRADING_TASK` / `CLOSED_TASK` i `bot.py`.
- **Index/råvaror/valutor:** ändra `TICKERS` (Yahoo Finance-symboler).
- **Tid:** ändra minuten i `.github/workflows/morgonbrev.yml` (båda raderna).
- **Kostnad:** varje brev blir uppskattningsvis runt 5–15 kr (sökningar + text), ca 150–450 kr/månad. Sänk `effort` till
  `"medium"` eller `max_uses` i `write_newsletter` om du vill få ner kostnaden.

*Brevet genereras automatiskt och kan innehålla fel. Det är inte investeringsrådgivning.*
