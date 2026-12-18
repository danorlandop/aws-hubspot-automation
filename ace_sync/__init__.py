"""ace_sync: sync HubSpot deals to AWS Partner Central (ACE) opportunities.

Runs in SHADOW mode by default: it decides, builds and validates every record
and writes what it *would* send, without making any write calls.
"""

__version__ = "0.1.0"
