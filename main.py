"""
main.py — CLI Entry Point

Usage:
    python main.py
"""

import asyncio
import sys

from config import validate_config
from scraper import MapsScraper
from utils import configure_logging, get_logger

# Initialise logging before anything else
configure_logging()
logger = get_logger()


import argparse

def main() -> None:
    validate_config()

    parser = argparse.ArgumentParser(description="Google Maps Scraper — GhostMaps")
    parser.add_argument("--term", type=str, help="Search term (e.g. 'dentists in Berlin')")
    parser.add_argument("--target", type=int, help="Desired quantity of results")
    args = parser.parse_args()

    print("\nGoogle Maps Scraper — GhostMaps\n")
    print("   Results will be saved to: /outputs\n")

    search_term = args.term or input("Search term (e.g. 'dentists in Berlin'): ").strip()
    if not search_term:
        logger.error("Search term cannot be empty.")
        sys.exit(1)

    if args.target is not None:
        quantity = args.target
    else:
        try:
            quantity = int(input("Desired quantity (e.g. 100): ").strip())
        except ValueError:
            logger.warning("Invalid quantity — defaulting to 50.")
            quantity = 50

    scraper = MapsScraper(search_term, quantity)

    try:
        asyncio.run(scraper.run())
    except KeyboardInterrupt:
        logger.warning("Interrupted by user. Saving partial results…")
        scraper.save_checkpoint()


if __name__ == "__main__":
    main()
