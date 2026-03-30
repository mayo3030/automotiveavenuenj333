# Automotive Avenues NJ — Inventory Scraper & Dashboard

A full-stack web app that scrapes all vehicles, photos, and details from [Automotive Avenues NJ](https://www.automotiveavenuesnj.com) and displays them in a sleek, searchable dashboard.

## How It Works

The scraper uses the dealership's **Algolia Search API** (the same API that powers their website search) to fetch all 1,000+ vehicles in seconds — no slow page-by-page HTML scraping needed. It then visits each vehicle's detail page to grab all photo URLs, and optionally downloads them to disk.

## Features

- **Algolia-Powered Scraper** — Fetches all 1,000+ vehicles in seconds via the site's search API
- **All Vehicle Details** — Year, make, model, trim, price, mileage, VIN, colors, engine, transmission, fuel type, MPG, and more
- **All Photos** — Scrapes every photo URL and optionally downloads them (organized by VIN)
- **React Dashboard** — Dark-themed, responsive UI with search, filters, sorting, and pagination
- **Image Gallery** — Click any car to see all photos in a full gallery with thumbnails
- **Auto-Scheduling** — Set it to re-scrape automatically (every 6 hours, daily, etc.)
- **REST API** — Node.js server with endpoints for inventory, filters, stats, and vehicle details

## Quick Start

### 1. Run the Scraper

```bash
# Scrape all vehicles + download all images (full scrape, ~20 min)
python3 scraper/scraper.py

# Scrape all vehicles, thumbnails only (fast, ~2 min)
python3 scraper/scraper.py --images-thumb

# Scrape data only, no images (fastest, ~10 sec)
python3 scraper/scraper.py --no-images
```

No `pip install` needed — the scraper uses only Python standard library (`urllib`, `json`, `re`).

### 2. Start the Web App

```bash
node server/server.js
```

Then open **http://localhost:3001** in your browser.

### 3. Auto-Schedule (Optional)

```bash
# Run every 6 hours (default)
python3 scraper/scheduler.py --run-now

# Custom interval (every 2 hours)
python3 scraper/scheduler.py --interval 2 --run-now
```

## API Endpoints

| Endpoint | Description |
|---|---|
| `GET /api/inventory` | All vehicles (supports `?search=`, `?make=`, `?sort=`, `?page=`, etc.) |
| `GET /api/vehicle/:vin` | Single vehicle by VIN |
| `GET /api/filters` | Available filter values (makes, models, years, etc.) |
| `GET /api/stats` | Inventory statistics (counts, averages, top makes) |
| `POST /api/scrape` | Trigger a new scrape from the dashboard |

## Project Structure

```
├── data/                  # Scraped data (auto-created)
│   ├── inventory.json     # All vehicle data
│   └── images/            # Photos organized by VIN
│       └── {VIN}/
│           ├── 000.jpg
│           └── ...
├── public/
│   └── index.html         # React frontend (single-file)
├── scraper/
│   ├── scraper.py         # Algolia API scraper (zero dependencies)
│   └── scheduler.py       # Auto-scheduling
├── server/
│   └── server.js          # Node.js API server (zero dependencies)
├── package.json
└── README.md
```

## Technical Details

The scraper connects to the Algolia search index used by the Dealer Inspire platform that powers the dealership's website. The Algolia credentials are public (embedded in the website's JavaScript), so no authentication is needed.

- **Algolia App ID**: `EHWUW84XVK`
- **Index**: `automotiveavenue_production_inventory`
- **Vehicles per request**: 100 (fetches all in ~10 API calls)
