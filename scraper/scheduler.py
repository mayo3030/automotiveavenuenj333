#!/usr/bin/env python3
"""
Auto-scheduler for the Automotive Avenues scraper.
Uses a simple sleep loop (no external dependencies).

Usage:
  python scheduler.py                  # Run every 6 hours
  python scheduler.py --interval 12    # Run every 12 hours
  python scheduler.py --interval 1     # Run every hour
  python scheduler.py --run-now        # Run immediately then continue schedule
"""

import time
import subprocess
import sys
import os
from datetime import datetime

SCRAPER_PATH = os.path.join(os.path.dirname(__file__), "scraper.py")


def run_scrape():
    """Execute the scraper as a subprocess."""
    print(f"\n{'='*50}")
    print(f"[SCHEDULER] Starting scrape at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*50}")

    try:
        result = subprocess.run(
            [sys.executable, SCRAPER_PATH],
            capture_output=False,
            text=True,
            timeout=3600  # 1 hour max
        )
        if result.returncode == 0:
            print(f"[SCHEDULER] Scrape completed successfully")
        else:
            print(f"[SCHEDULER] Scrape exited with code {result.returncode}")
    except subprocess.TimeoutExpired:
        print(f"[SCHEDULER] Scrape timed out after 1 hour")
    except Exception as e:
        print(f"[SCHEDULER] Error running scraper: {e}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Schedule automatic scraping")
    parser.add_argument("--interval", type=int, default=6, help="Hours between scrapes (default: 6)")
    parser.add_argument("--run-now", action="store_true", help="Run immediately then continue schedule")
    args = parser.parse_args()

    interval_seconds = args.interval * 3600

    print(f"Automotive Avenues NJ - Scrape Scheduler")
    print(f"{'='*50}")
    print(f"Schedule: Every {args.interval} hour(s)")
    print(f"Scheduler started. Press Ctrl+C to stop.\n")

    if args.run_now:
        run_scrape()

    try:
        while True:
            next_run = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            print(f"[SCHEDULER] Next scrape in {args.interval} hour(s)...")
            time.sleep(interval_seconds)
            run_scrape()
    except KeyboardInterrupt:
        print("\n[SCHEDULER] Stopped.")
