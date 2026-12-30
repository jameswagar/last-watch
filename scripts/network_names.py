"""Display names; source identifiers remain unchanged in storage."""

from functools import lru_cache
from html import escape
from pathlib import Path

BRANDS = {'bluesky': 'Bluesky', 'linkedin': 'LinkedIn', 'tiktok': 'TikTok',
          'youtube': 'YouTube', 'rss': 'RSS', 'whatsapp': 'WhatsApp',
          'imessage': 'iMessage', 'thereal': 'THE REAL', 'sms': 'SMS'}


def network_name(identifier):
    return BRANDS.get(identifier.casefold(), identifier.title())

@lru_cache(maxsize=None)
def network_mark(identifier):
    """Inline a vendored brand mark, or keep the label for networks without one."""
    key = identifier.casefold()
    if key == 'facebook messenger':
        key = 'messenger'
    if key in {'facebook', 'instagram', 'linkedin', 'x', 'bluesky', 'youtube', 'tiktok', 'mastodon', 'messenger'}:
        return (Path(__file__).with_name('network_icons') / f'{key}.svg').read_text().strip()
    return escape(network_name(identifier))
