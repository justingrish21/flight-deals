# Flight Deals (personal AirClub replacement)

Checks the cheapest round-trip fares from DTW, GRR and TVC every 3 hours. It compares each route to its normal price and sends a push to your iPhone when a fare is 35%+ below normal. It also watches your Punta Cana March trip and pushes when that price hits a new low. Costs $0 to run.

## Setup (about 20 minutes, one time)

1. **Fare data (free):** sign up at travelpayouts.com and join the **Aviasales** program. Then copy your token from **Profile → API token**.
2. **Push alerts (free):** install the **ntfy** app on your iPhone. Tap **+** and subscribe to a topic with a long random name, e.g. `justin-deals-7q4kz91m`. Anyone who knows the name can read it, so keep it random.
3. **GitHub:** create a new **public** repo called `flight-deals` and upload this folder, or tell Claude Code: *"push this folder to a new public repo called flight-deals"*. Public is needed for the free deals page. Your token stays private in Secrets.
4. **Secrets:** in the repo go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `TRAVELPAYOUTS_TOKEN` = your token from step 1
   - `NTFY_TOPIC` = your topic name from step 2
5. **First run:** open **Actions → Check flight deals → Run workflow**. After that it runs on its own every 3 hours.
6. **Deals page (optional):** go to **Settings → Pages**, set Source to **Deploy from a branch**, branch `main`, folder `/docs`. Open the URL on your iPhone, then **Share → Add to Home Screen**.

To test pushes from your computer: `NTFY_TOPIC=your-topic python3 tracker.py --test-notify`

## The app

The deals page is a full app: a deal feed with filters, a map, deal pages and a watchlist. Tapping a push opens that deal's page, and **Book flight** takes you to Google Flights for those exact dates. Add it to your home screen from Safari (Share → Add to Home Screen) and it opens full-screen like a normal app. Destination photos come from Wikipedia. Push titles and one-line descriptions for popular destinations live in `destinations.json`; add your own the same way.

## Tuning (`config.json`)

| Setting | What it does |
|---|---|
| `origins` | Home airports |
| `drop_pct` | How far below normal counts as a deal (0.35 = 35% off) |
| `max_price`, `max_stops` | Hard limits |
| `min_nights`, `max_nights` | Trip length |
| `only_destinations` / `exclude_destinations` | Airport codes to limit to or skip, e.g. `["LAS","MCO"]` |
| `watchlist` | Specific trips. Set `target_price` to a number to only get pushed at or below it. Leave it `null` to get pushed on every new low (5%+ drop) |

## Good to know

- It needs a few runs to learn each route's normal price, so expect few or no deals the first day.
- Prices come from fares other Aviasales users found in the last 48 hours. Popular routes from DTW will be well covered; TVC routes may be thin.
- Always confirm the price on Google Flights before you book.
- GitHub can pause scheduled runs on repos with no activity. The bot commits after every run, which should keep it active. If it ever stops, re-enable it in the Actions tab.
