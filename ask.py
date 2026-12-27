#!/usr/bin/env python
"""Türkçe doğal dil → SQL → cevap. Kullanım için: python ask.py --help"""

import sys

from nl2sql.cli import main

if __name__ == "__main__":
    sys.exit(main())
