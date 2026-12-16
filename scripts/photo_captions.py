"""Text-only descriptions of individually inspected image attachments."""
from html import escape, unescape
from hashlib import sha256
import re
from urllib.parse import urlsplit

PHOTO_LINK = re.compile(r'(<a href="([^"<>]+)"[^>]*>[^<]*</a>)( <span class="photo-description"[^>]*>.*?</span>)?')


def key(url):
    parts = urlsplit(url)
    paths = {'media.licdn.com': '/dms/image/', 'pbs.twimg.com': '/media/'}
    if parts.scheme == 'https' and parts.netloc in paths and parts.path.startswith(paths[parts.netloc]):
        return parts.netloc + parts.path
    return ''


def annotate(html, captions):
    """Apply captions to an existing dashboard snapshot without fetching or rebuilding posts."""
    seen = {}

    def render(match):
        image = key(unescape(match[2]))
        description = captions.get(image)
        if not description:
            return match[0]
        occurrence = seen[image] = seen.get(image, 0) + 1
        anchor = 'photo-' + sha256(f'{image}:{occurrence}'.encode()).hexdigest()[:16]
        return (f'{match[1]} <span class="photo-description" id="{anchor}">'
                f'<br><strong>Image description:</strong> {escape(description)}</span>')

    return PHOTO_LINK.sub(render, html)
