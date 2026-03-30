#!/usr/bin/env python3
"""
Automotive Avenues NJ - Inventory Scraper (Algolia API)
=======================================================
Fetches ALL vehicles directly from the dealership's Algolia search API.
This is 100x faster than HTML scraping — gets 1,000+ vehicles in seconds.

Usage:
    python3 scraper.py                    # Full scrape with all images
    python3 scraper.py --no-images        # Data only, skip image download
    python3 scraper.py --images-thumb     # Data + thumbnail images only
"""

import json
import math
import os
import re
import ssl
import sys
import threading
import time
import urllib.request
import urllib.parse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── Configuration ────────────────────────────────────────────────────────────

BASE_URL = "https://www.automotiveavenuesnj.com"

# Algolia search API (publicly exposed by the Dealer Inspire platform)
ALGOLIA_APP_ID = os.environ.get("ALGOLIA_APP_ID", "EHWUW84XVK")
ALGOLIA_API_KEY = os.environ.get("ALGOLIA_API_KEY", "fb58227032e79f03b9b820cbaea7f8fb")
ALGOLIA_INDEX = os.environ.get("ALGOLIA_INDEX", "automotiveavenue_production_inventory")
ALGOLIA_URL = f"https://{ALGOLIA_APP_ID}-dsn.algolia.net/1/indexes/{ALGOLIA_INDEX}/query"

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
IMAGE_DIR = os.path.join(DATA_DIR, "images")
OUTPUT_FILE = os.path.join(DATA_DIR, "inventory.json")

MAX_IMAGE_WORKERS = 10
VEHICLES_PER_PAGE = 100

HEADERS = {
    "X-Algolia-Application-Id": ALGOLIA_APP_ID,
    "X-Algolia-API-Key": ALGOLIA_API_KEY,
    "Content-Type": "application/json",
}

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
    "Referer": BASE_URL + "/",
    "Connection": "keep-alive",
}

# SSL context that works on Windows (avoids certificate verification issues)
SSL_CTX = ssl.create_default_context()
try:
    SSL_CTX.load_default_certs()
except Exception:
    pass
# Fallback: if SSL still fails, we'll use an unverified context (only if explicitly allowed)
if os.environ.get("SCRAPER_ALLOW_INSECURE_SSL") == "1":
    SSL_CTX_NOVERIFY = ssl._create_unverified_context()
else:
    SSL_CTX_NOVERIFY = None

# Track image scrape errors for logging (thread-safe)
_image_errors = {"count": 0, "samples": []}
_image_errors_lock = threading.Lock()


# ─── Algolia API ──────────────────────────────────────────────────────────────

def algolia_search(query="", page=0, hits_per_page=100, filters='type:Used OR type:"Certified Used"'):
    """Query the Algolia search API."""
    payload = json.dumps({
        "query": query,
        "page": page,
        "hitsPerPage": hits_per_page,
        "filters": filters,
    }).encode("utf-8")

    req = urllib.request.Request(ALGOLIA_URL, data=payload, headers=HEADERS, method="POST")

    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except ssl.SSLError:
            if SSL_CTX_NOVERIFY is not None:
                try:
                    print("  [!] WARNING: Using unverified SSL — connection is not secure", flush=True)
                    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX_NOVERIFY) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except Exception as e:
                    print(f"  [!] Algolia request failed (attempt {attempt+1}): {e}")
                    if attempt < 2:
                        time.sleep(2 ** attempt)
            else:
                print(f"  [!] SSL verification failed and SCRAPER_ALLOW_INSECURE_SSL not set: {e}")
                if attempt < 2:
                    time.sleep(2 ** attempt)
        except Exception as e:
            print(f"  [!] Algolia request failed (attempt {attempt+1}): {e}")
            if attempt < 2:
                time.sleep(2 ** attempt)
    return None


def build_algolia_filters(make=None, model=None, year_min=None, year_max=None,
                          price_min=None, price_max=None, body_style=None,
                          drivetrain=None, fuel_type=None, location=None):
    """Build an Algolia filter string from user parameters."""
    parts = ['type:Used OR type:"Certified Used"']

    if make:
        parts.append(f'make:"{make}"')
    if model:
        parts.append(f'model:"{model}"')
    if body_style:
        parts.append(f'body:"{body_style}"')
    if drivetrain:
        parts.append(f'drivetrain:"{drivetrain}"')
    if fuel_type:
        parts.append(f'fueltype:"{fuel_type}"')
    if location:
        parts.append(f'location:"{location}"')

    # Numeric ranges
    numeric = []
    if year_min:
        numeric.append(f"year >= {year_min}")
    if year_max:
        numeric.append(f"year <= {year_max}")
    if price_min:
        numeric.append(f"our_price >= {price_min}")
    if price_max:
        numeric.append(f"our_price <= {price_max}")

    # Combine: facet filters use AND, wrapped in parens, numeric added with AND
    base = f"({parts[0]})"
    facets = " AND ".join(f'{p}' for p in parts[1:])
    combined = base
    if facets:
        combined += f" AND {facets}"
    if numeric:
        combined += " AND " + " AND ".join(numeric)

    return combined


def fetch_all_vehicles(query="", algolia_filters=None, start_page=0, max_pages=None, limit=None):
    """Fetch vehicles from the Algolia index with optional filters."""
    print("  Querying Algolia API...")

    filters = algolia_filters or 'type:Used OR type:"Certified Used"'
    if algolia_filters:
        print(f"  Filters: {filters}")
    if query:
        print(f"  Search query: {query}")

    # First request to get total count
    result = algolia_search(query=query, page=start_page, hits_per_page=VEHICLES_PER_PAGE, filters=filters)
    if not result:
        print("  [!] Failed to reach Algolia API")
        return []

    total = result["nbHits"]
    total_pages = result["nbPages"]
    all_vehicles = result["hits"]

    if max_pages is not None:
        total_pages = min(total_pages, start_page + max_pages)

    # Calculate pages needed if limit is set (for early stop)
    pages_to_fetch = total_pages - start_page
    if limit and limit > 0:
        pages_needed = math.ceil(limit / VEHICLES_PER_PAGE)
        pages_to_fetch = min(pages_to_fetch, pages_needed)
        print(f"  Fetching all vehicles... {total} matched, {pages_to_fetch} pages needed for limit {limit}")
    else:
        print(f"  Fetching all vehicles... {total} matched, {pages_to_fetch} pages to fetch")

    # Fetch remaining pages
    for page in range(start_page + 1, start_page + pages_to_fetch):
        result = algolia_search(query=query, page=page, hits_per_page=VEHICLES_PER_PAGE, filters=filters)
        if result and result.get("hits"):
            all_vehicles.extend(result["hits"])
            print(f"  [{len(all_vehicles)}/{total}] Fetching vehicles (page {page + 1}/{total_pages})", flush=True)
        else:
            print(f"  [!] Failed to fetch page {page}")

        # Stop early if we have enough for the limit
        if limit and limit > 0 and len(all_vehicles) >= limit:
            break

    # Apply limit
    if limit and limit > 0:
        all_vehicles = all_vehicles[:limit]
        print(f"  Limiting to {limit} vehicles")

    print(f"  Total fetched: {len(all_vehicles)} vehicles")
    return all_vehicles


# ─── Data Transformation ─────────────────────────────────────────────────────

def transform_vehicle(hit):
    """Transform an Algolia hit into our standardized vehicle format."""
    price = None
    for field in ["price", "our_price"]:
        val = hit.get(field)
        if val:
            try:
                price = int(val)
                if price > 0:
                    break
            except (ValueError, TypeError):
                pass

    msrp = None
    if hit.get("msrp"):
        try:
            msrp = int(hit["msrp"])
        except (ValueError, TypeError):
            pass

    return {
        "url": hit.get("link", ""),
        "vin": hit.get("vin", ""),
        "stock": hit.get("stock", ""),
        "year": int(hit.get("year", 0)) or None,
        "make": hit.get("make", ""),
        "model": hit.get("model", ""),
        "trim": hit.get("trim", ""),
        "raw_title": hit.get("title_vrp", ""),
        "price": price,
        "msrp": msrp,
        "mileage": int(hit.get("miles", 0)) or None,
        "body_style": hit.get("body", ""),
        "drivetrain": hit.get("drivetrain", ""),
        "engine": hit.get("engine_description", ""),
        "transmission": hit.get("transmission_description", ""),
        "fuel_type": hit.get("fueltype", ""),
        "exterior_color": hit.get("ext_color", ""),
        "interior_color": hit.get("int_color", ""),
        "mpg_city": int(hit.get("city_mpg", 0)) or None,
        "mpg_highway": int(hit.get("hw_mpg", 0)) or None,
        "doors": int(hit.get("doors", 0)) or None,
        "cylinders": int(hit.get("cylinders", 0)) or None,
        "location": hit.get("location", ""),
        "thumbnail": hit.get("thumbnail", ""),
        "days_in_stock": hit.get("days_in_stock", 0),
        "date_in_stock": hit.get("date_in_stock", ""),
        "type": hit.get("type", ""),
        "features": hit.get("features", []),
        "images": [hit["thumbnail"]] if hit.get("thumbnail") else [],
        "image_count": 1 if hit.get("thumbnail") else 0,
        "scraped_at": datetime.now().isoformat(),
    }


# ─── Image Scraping ──────────────────────────────────────────────────────────

def fetch_vehicle_images(vehicle_url):
    """Fetch all image URLs from a vehicle detail page."""
    global _image_errors, _image_errors_lock

    # Ensure we have an absolute URL
    url = vehicle_url
    if url.startswith("/"):
        url = BASE_URL + url
    elif not url.startswith("http"):
        url = BASE_URL + "/" + url

    # Try with verified SSL first, then unverified as fallback
    html = None
    ssl_contexts = [SSL_CTX]
    if SSL_CTX_NOVERIFY is not None:
        ssl_contexts.append(SSL_CTX_NOVERIFY)

    for ssl_ctx in ssl_contexts:
        try:
            req = urllib.request.Request(url, headers=HTTP_HEADERS)
            with urllib.request.urlopen(req, timeout=20, context=ssl_ctx) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            break  # Success
        except ssl.SSLError:
            continue  # Try next SSL context
        except Exception as e:
            # Log the error for debugging (thread-safe)
            with _image_errors_lock:
                _image_errors["count"] += 1
                if len(_image_errors["samples"]) < 5:
                    _image_errors["samples"].append(f"{type(e).__name__}: {e} (url={url})")
            return []

    if not html:
        with _image_errors_lock:
            _image_errors["count"] += 1
            if len(_image_errors["samples"]) < 5:
                _image_errors["samples"].append(f"SSL failed for all contexts (url={url})")
        return []

    # Extract all vehicle image URLs from the page HTML
    pattern = r'https?://vehicle-images\.carscommerce\.inc/[^\s"\'<>]+\.(?:jpg|jpeg|png|webp)'
    matches = re.findall(pattern, html, re.IGNORECASE)

    if not matches:
        # Try alternate image patterns (some pages use different CDN or data attributes)
        alt_patterns = [
            r'https?://[^\s"\'<>]+/photo/[^\s"\'<>]+\.(?:jpg|jpeg|png|webp)',
            r'"(https?://[^\s"<>]+\.(?:jpg|jpeg|png|webp))"[^>]*data-(?:src|image|photo)',
            r'data-src="(https?://[^\s"<>]+\.(?:jpg|jpeg|png|webp))"',
            r'srcset="(https?://[^\s"<>]+\.(?:jpg|jpeg|png|webp))',
        ]
        for alt_pat in alt_patterns:
            alt_matches = re.findall(alt_pat, html, re.IGNORECASE)
            if alt_matches:
                matches = alt_matches
                break

    # Remove thumbnail variants to get full-size images
    full_images = list(dict.fromkeys(
        re.sub(r'/thumbnails/(?:large|small|medium)/', '/', img_url)
        for img_url in matches
    ))
    return full_images


def scrape_all_images(vehicles):
    """Fetch all image URLs for all vehicles using their detail pages."""
    global _image_errors
    _image_errors = {"count": 0, "samples": []}

    print(f"\n  Scraping image URLs from {len(vehicles)} vehicle pages...", flush=True)

    # Quick connectivity test with first vehicle that has a URL
    test_vehicle = next((v for v in vehicles if v.get("url")), None)
    if test_vehicle:
        test_url = test_vehicle["url"]
        if test_url.startswith("/"):
            test_url = BASE_URL + test_url
        elif not test_url.startswith("http"):
            test_url = BASE_URL + "/" + test_url
        print(f"  Testing connectivity: {test_url[:80]}...", flush=True)
        test_imgs = fetch_vehicle_images(test_vehicle["url"])
        if test_imgs:
            print(f"  Connectivity OK — found {len(test_imgs)} images on test page", flush=True)
        else:
            print(f"  [!] WARNING: Test page returned 0 images", flush=True)
            if _image_errors["samples"]:
                print(f"  [!] Error: {_image_errors['samples'][0]}", flush=True)
            # Reset error tracking for the full run
            _image_errors = {"count": 0, "samples": []}

    def process(v):
        if not v["url"]:
            return v["vin"], []
        images = fetch_vehicle_images(v["url"])
        return v["vin"], images

    vin_images = {}
    with ThreadPoolExecutor(max_workers=MAX_IMAGE_WORKERS) as executor:
        futures = {executor.submit(process, v): v for v in vehicles}
        done = 0
        total = len(vehicles)
        vehicles_with_images = 0
        for future in as_completed(futures):
            vin, images = future.result()
            vin_images[vin] = images
            done += 1
            if images:
                vehicles_with_images += 1
            if done % 20 == 0 or done == total:
                print(f"  [{done}/{total}] Scraping images... ({vehicles_with_images} vehicles have images so far)", flush=True)

    # Report errors
    if _image_errors["count"] > 0:
        print(f"\n  [!] IMAGE SCRAPING ERRORS: {_image_errors['count']} requests failed", flush=True)
        for sample in _image_errors["samples"]:
            print(f"      {sample}", flush=True)
        if _image_errors["count"] > 5:
            print(f"      ... and {_image_errors['count'] - 5} more errors", flush=True)

    # Merge images back into vehicles
    total_images = 0
    for v in vehicles:
        imgs = vin_images.get(v["vin"], [])
        if imgs:
            v["images"] = imgs
            v["image_count"] = len(imgs)
            total_images += len(imgs)

    print(f"  Found {total_images} total images across {len(vehicles)} vehicles ({vehicles_with_images} had images)", flush=True)
    return vehicles


def download_image(url, vin, index):
    """Download a single image file."""
    try:
        vin_dir = os.path.join(IMAGE_DIR, vin)
        os.makedirs(vin_dir, exist_ok=True)

        ext = os.path.splitext(url.split("?")[0])[-1] or ".jpg"
        filepath = os.path.join(vin_dir, f"{index:03d}{ext}")

        if os.path.exists(filepath):
            return filepath

        req = urllib.request.Request(url, headers=HTTP_HEADERS)
        ssl_contexts = [SSL_CTX]
        if SSL_CTX_NOVERIFY is not None:
            ssl_contexts.append(SSL_CTX_NOVERIFY)

        for ssl_ctx in ssl_contexts:
            try:
                with urllib.request.urlopen(req, timeout=30, context=ssl_ctx) as resp:
                    with open(filepath, "wb") as f:
                        f.write(resp.read())
                return filepath
            except ssl.SSLError:
                continue
        return None
    except Exception as e:
        return None


def download_all_images(vehicles):
    """Download all image files to disk."""
    total = sum(len(v.get("images", [])) for v in vehicles)
    print(f"\n  Downloading {total} images to disk...")

    downloaded = 0
    for i, v in enumerate(vehicles):
        vin = v.get("vin", "unknown")
        images = v.get("images", [])
        if not images:
            continue

        local_images = []
        for idx, url in enumerate(images):
            path = download_image(url, vin, idx)
            if path:
                rel = os.path.relpath(path, DATA_DIR)
                local_images.append(rel)
                downloaded += 1

        v["local_images"] = local_images

        if (i + 1) % 50 == 0:
            print(f"  Progress: {i+1}/{len(vehicles)} vehicles ({downloaded} images downloaded)")

    print(f"  Downloaded {downloaded}/{total} images")


# ─── Main ─────────────────────────────────────────────────────────────────────

def run_scraper(download_imgs=True, thumbnails_only=False,
                query="", make=None, model=None,
                year_min=None, year_max=None,
                price_min=None, price_max=None,
                body_style=None, drivetrain=None, fuel_type=None,
                location=None, start_page=0, max_pages=None, limit=None,
                append=False):
    """Main scraper entry point with optional filters."""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(IMAGE_DIR, exist_ok=True)

    # Build filter description
    active_filters = []
    if make: active_filters.append(f"make={make}")
    if model: active_filters.append(f"model={model}")
    if year_min: active_filters.append(f"year>={year_min}")
    if year_max: active_filters.append(f"year<={year_max}")
    if price_min: active_filters.append(f"price>=${price_min}")
    if price_max: active_filters.append(f"price<=${price_max}")
    if body_style: active_filters.append(f"body={body_style}")
    if drivetrain: active_filters.append(f"drivetrain={drivetrain}")
    if fuel_type: active_filters.append(f"fuel={fuel_type}")
    if location: active_filters.append(f"location={location}")
    if limit: active_filters.append(f"limit={limit}")
    if start_page: active_filters.append(f"start_page={start_page}")
    if max_pages: active_filters.append(f"max_pages={max_pages}")

    print(f"\n{'='*60}")
    print(f"  AUTOMOTIVE AVENUES NJ — INVENTORY SCRAPER")
    print(f"  Method: Algolia Search API (fast)")
    if query:
        print(f"  Search: \"{query}\"")
    if active_filters:
        print(f"  Filters: {', '.join(active_filters)}")
    else:
        print(f"  Mode: Full scrape (all vehicles)")
    print(f"  Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}")

    # Build Algolia filters
    algolia_filters = build_algolia_filters(
        make=make, model=model, year_min=year_min, year_max=year_max,
        price_min=price_min, price_max=price_max, body_style=body_style,
        drivetrain=drivetrain, fuel_type=fuel_type, location=location,
    )

    # Step 1: Fetch vehicles from Algolia
    print(f"\n[1/4] Fetching vehicle data from Algolia...")
    raw_vehicles = fetch_all_vehicles(
        query=query, algolia_filters=algolia_filters,
        start_page=start_page, max_pages=max_pages, limit=limit,
    )
    if not raw_vehicles:
        print("  [!] No vehicles found. Exiting.")
        return None

    # Step 2: Transform data
    print(f"\n[2/4] Transforming {len(raw_vehicles)} vehicles...")
    vehicles = [transform_vehicle(hit) for hit in raw_vehicles]
    vehicles.sort(key=lambda v: (v.get("price") is None, v.get("price") or 0))

    # Step 3: Scrape full image URLs from detail pages
    if download_imgs and not thumbnails_only:
        print(f"\n[3/4] Scraping full image URLs from vehicle pages...")
        vehicles = scrape_all_images(vehicles)
    else:
        print(f"\n[3/4] Skipping full image scrape (using thumbnails)")

    # Step 4: Download images to disk
    if download_imgs:
        print(f"\n[4/4] Downloading images...")
        download_all_images(vehicles)
    else:
        print(f"\n[4/4] Skipping image download")

    # Append mode: merge with existing data
    if append and os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE) as f:
                existing = json.load(f)
            existing_vins = {v["vin"] for v in existing.get("vehicles", [])}
            new_vehicles = [v for v in vehicles if v["vin"] not in existing_vins]
            updated = [v for v in vehicles if v["vin"] in existing_vins]
            # Update existing, add new
            existing_map = {v["vin"]: v for v in existing.get("vehicles", [])}
            for v in updated:
                existing_map[v["vin"]] = v
            all_vehicles = list(existing_map.values()) + new_vehicles
            all_vehicles.sort(key=lambda v: (v.get("price") is None, v.get("price") or 0))
            vehicles = all_vehicles
            print(f"  Append mode: {len(new_vehicles)} new, {len(updated)} updated, {len(vehicles)} total")
        except Exception as e:
            print(f"  [!] Could not append to existing data: {e}")

    # Save output
    output = {
        "scraped_at": datetime.now().isoformat(),
        "total_vehicles": len(vehicles),
        "source": "algolia_api",
        "filters_used": active_filters if active_filters else ["all"],
        "algolia": {
            "app_id": ALGOLIA_APP_ID,
            "index": ALGOLIA_INDEX,
        },
        "dealer": {
            "name": "Automotive Avenues",
            "website": BASE_URL,
            "locations": [
                {"name": "Wall", "address": "5011 Route 33, Wall, NJ 07727", "phone": "(844) 455-4372"},
                {"name": "Sewell", "address": "573 Delsea Drive, Sewell, NJ 08080", "phone": "(856) 881-2869"},
            ],
        },
        "vehicles": vehicles,
    }

    with open(OUTPUT_FILE, "w") as f:
        json.dump(output, f, indent=2)

    prices = [v["price"] for v in vehicles if v["price"]]
    total_imgs = sum(v.get("image_count", 0) for v in vehicles)
    makes = len(set(v["make"] for v in vehicles if v["make"]))

    print(f"\n{'='*60}")
    print(f"  SCRAPE COMPLETE!")
    print(f"  Vehicles: {len(vehicles)}")
    print(f"  Makes: {makes}")
    print(f"  Price range: ${min(prices):,} — ${max(prices):,}")
    print(f"  Total images: {total_imgs:,}")
    print(f"  Output: {OUTPUT_FILE}")
    print(f"  Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}\n")

    return output


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Scrape Automotive Avenues NJ inventory via Algolia API")

    # Image options
    parser.add_argument("--no-images", action="store_true", help="Skip downloading images entirely")
    parser.add_argument("--images-thumb", action="store_true", help="Download thumbnail images only (faster)")

    # Filter options
    parser.add_argument("--query", "-q", type=str, default="", help="Search query text (e.g. 'sedan leather')")
    parser.add_argument("--make", type=str, help="Filter by make (e.g. BMW, Toyota, Ford)")
    parser.add_argument("--model", type=str, help="Filter by model (e.g. Camry, 3 Series)")
    parser.add_argument("--year-min", type=int, help="Minimum year (e.g. 2020)")
    parser.add_argument("--year-max", type=int, help="Maximum year (e.g. 2024)")
    parser.add_argument("--price-min", type=int, help="Minimum price (e.g. 10000)")
    parser.add_argument("--price-max", type=int, help="Maximum price (e.g. 50000)")
    parser.add_argument("--body-style", type=str, help="Body style (e.g. Cars, SUVs, Trucks)")
    parser.add_argument("--drivetrain", type=str, help="Drivetrain (e.g. AWD, FWD, RWD, 4WD)")
    parser.add_argument("--fuel-type", type=str, help="Fuel type (e.g. Gasoline, Electric, Hybrid)")
    parser.add_argument("--location", type=str, help="Dealer location name")

    # Pagination options
    parser.add_argument("--start-page", type=int, default=0, help="Start from this Algolia page (0-indexed)")
    parser.add_argument("--max-pages", type=int, help="Max number of pages to fetch")
    parser.add_argument("--limit", type=int, help="Max number of vehicles to return")

    # Merge mode
    parser.add_argument("--append", action="store_true", help="Merge results into existing inventory.json instead of replacing")

    args = parser.parse_args()

    run_scraper(
        download_imgs=not args.no_images,
        thumbnails_only=args.images_thumb,
        query=args.query,
        make=args.make,
        model=args.model,
        year_min=args.year_min,
        year_max=args.year_max,
        price_min=args.price_min,
        price_max=args.price_max,
        body_style=args.body_style,
        drivetrain=args.drivetrain,
        fuel_type=args.fuel_type,
        location=args.location,
        start_page=args.start_page,
        max_pages=args.max_pages,
        limit=args.limit,
        append=args.append,
    )
