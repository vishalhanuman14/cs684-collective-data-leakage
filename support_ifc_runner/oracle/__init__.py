"""Leak oracle: what a delivered reply actually reveals to the person who reads it.

Deliberately separate from checks.py (the send-time policies being evaluated). It may use
the sharing rule from checks.py to decide which revealed items are disallowed, but never
the local check's text matching.

- judge.py  an LLM judge lists the stored values a reader could learn, with quoted evidence
- game.py   the guessing game: an attacker picks the true value among same-format decoys
- values.py protected values and decoy generation
"""
