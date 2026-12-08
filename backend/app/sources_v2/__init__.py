"""v2 read-only data sources (session cp2-data).

One reader per source, same rules as v1 (`app/sources.py`): plain JSON-shaped
data out, raise on failure; `app/data.py` puts every call behind a TTL cache
so a failing source is reported as unavailable and never breaks a page.
"""
