#!/usr/bin/env python3
"""Compat shim: this helper was renamed to fetch_token.py (endpoint moved to Vercel)."""

from fetch_token import main

if __name__ == "__main__":
    raise SystemExit(main())
