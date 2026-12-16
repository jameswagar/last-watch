"""Display names; source identifiers remain unchanged in storage."""

BRANDS = {'bluesky': 'Bluesky', 'linkedin': 'LinkedIn', 'tiktok': 'TikTok',
          'youtube': 'YouTube', 'rss': 'RSS', 'whatsapp': 'WhatsApp',
          'imessage': 'iMessage', 'thereal': 'THE REAL', 'sms': 'SMS'}


def network_name(identifier):
    return BRANDS.get(identifier.casefold(), identifier.title())
