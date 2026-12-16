"""Facebook shows who a post was with, where, and a feeling in the line that names the author
("Ada is with Bob and 3 others."), and "X posted to Y" when someone writes on another page. Collectors keep that
line verbatim; this is the single place that reads it, so a new phrasing is fixed here and covered by tests."""
import re

LINE = re.compile(r'^(?P<name>.+?) (?P<kw>is with|was with|is at|was at|is in|was in|is feeling|was feeling|is celebrating|was celebrating|posted to) (?P<rest>.+)$')
LABEL = {'with': 'With', 'at': 'At', 'in': 'In', 'feeling': 'Feeling', 'celebrating': 'Celebrating', 'posted to': 'Posted to'}


def parse(author):
    """Context for a post, or None when the author line says nothing beyond the name."""
    m = LINE.match(author.strip()) if isinstance(author, str) else None
    if not m:
        return None
    label = LABEL[m['kw'].split(' ', 1)[1] if m['kw'].startswith(('is ', 'was ')) else m['kw']]
    return {'kind': None, 'shared': None, 'companies': [], 'people': [], 'photos': [], 'videos': 0,
            'note': f"{label} {m['rest'].strip().rstrip('.')}"}
