#!/usr/bin/env python3
"""last-watch doctor: verify the few things Last Watch depends on and say exactly what is missing.

Required: Python >= 3.10, Node >= 22, a Chromium-family browser, a Beeper endpoint (Desktop API or the beeper CLI).
Optional: a visible Last Watch browser with a debug port, an OpenCode Go key for the post judge.
Probes are injected so every rule is testable without touching the machine. Read-only; never prints secrets.
"""
import json, os, platform, re, shutil, socket, subprocess, sys
from pathlib import Path

PASS, WARN, FAIL = 'pass', 'warn', 'fail'
MIN_PYTHON, MIN_NODE = (3, 10), 22
DEBUG_PORT, BEEPER_PORT = 9333, 23373


def chrome_candidates(system=None):
    system = system or platform.system()
    if system == 'Darwin':
        return ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/Applications/Chromium.app/Contents/MacOS/Chromium',
                '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser']
    if system == 'Windows':
        defaults = {'PROGRAMFILES': r'C:\Program Files', 'PROGRAMFILES(X86)': r'C:\Program Files (x86)', 'LOCALAPPDATA': ''}
        roots = [os.environ.get(k) or d for k, d in defaults.items()]
        return [str(Path(r) / 'Google/Chrome/Application/chrome.exe') for r in roots if r]
    return ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'brave-browser']


def parse_node_major(text):
    m = re.match(r'v?(\d+)\.', text.strip())
    return int(m.group(1)) if m else None


def check_python(version):
    ok = tuple(version[:2]) >= MIN_PYTHON
    return (PASS if ok else FAIL, f'Python {version[0]}.{version[1]}' + ('' if ok else f' (need >= {MIN_PYTHON[0]}.{MIN_PYTHON[1]})'))


def check_node(version_text):
    if version_text is None:
        return FAIL, f'Node.js not found (need >= {MIN_NODE}); install from https://nodejs.org'
    major = parse_node_major(version_text)
    if major is None:
        return FAIL, f'Node.js version not understood: {version_text.strip()!r}'
    return (PASS, f'Node {version_text.strip()}') if major >= MIN_NODE else (FAIL, f'Node {version_text.strip()} (need >= {MIN_NODE} for the built-in WebSocket)')


def check_browser(found):
    return (PASS, f'Browser: {found}') if found else (FAIL, 'No Chrome/Chromium/Brave found; install one and rerun')


def check_beeper(port_open, cli_path):
    if port_open:
        return PASS, f'Beeper Desktop API listening on 127.0.0.1:{BEEPER_PORT}'
    if cli_path:
        return WARN, f'Beeper Desktop API not running; the beeper CLI is available at {cli_path}'
    return FAIL, f'No Beeper endpoint: start Beeper Desktop with its API enabled (Settings > Developers) or install the beeper CLI'


def check_debug_browser(port_open):
    return (PASS, f'Last Watch browser debug port {DEBUG_PORT} is open') if port_open else \
        (WARN, f'No Last Watch browser on 127.0.0.1:{DEBUG_PORT}; collectors that read signed-in sites will ask you to open it')


def check_judge_key(present):
    return (PASS, 'OpenCode Go key present (value not shown)') if present else \
        (WARN, 'No OPENCODE_GO_API_KEY; posts will be labeled by rules only (marked unjudged)')


def run_checks(probes):
    rows = [('python', *check_python(probes['python'])),
            ('node', *check_node(probes['node'])),
            ('browser', *check_browser(probes['browser'])),
            ('beeper', *check_beeper(probes['beeper_port'], probes['beeper_cli'])),
            ('debug-browser', *check_debug_browser(probes['debug_port'])),
            ('judge-key', *check_judge_key(probes['judge_key']))]
    return rows


def port_open(port, host='127.0.0.1', timeout=1.0):
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def real_probes():
    node = None
    if shutil.which('node'):
        node = subprocess.run(['node', '--version'], capture_output=True, text=True, timeout=10).stdout
    browser = next((c for c in chrome_candidates() if Path(c).exists() or shutil.which(c)), None)
    key = bool(os.environ.get('OPENCODE_GO_API_KEY'))
    env = Path.home() / '.hermes/.env'
    if not key and env.exists():
        key = any(line.startswith('OPENCODE_GO_API_KEY=') and line.split('=', 1)[1].strip() for line in env.read_text().splitlines())
    return {'python': sys.version_info[:3], 'node': node, 'browser': browser, 'beeper_port': port_open(BEEPER_PORT),
            'beeper_cli': shutil.which('beeper'), 'debug_port': port_open(DEBUG_PORT), 'judge_key': key}


def main(argv=None):
    rows = run_checks(real_probes())
    for name, status, message in rows:
        print(f'{status.upper():4}  {name:14} {message}')
    failed = [n for n, s, _ in rows if s == FAIL]
    print('\nReady.' if not failed else f'\nNot ready: fix {", ".join(failed)}.')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
