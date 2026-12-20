"""Read-only relationship evidence from this Mac: Beeper direct chats and Godwit mail headers.

Emits one JSON document on stdout (peers, events, coverage). It never reads message bodies and is
self-contained, so it can run on another Mac by piping this file to `python3 -` over ssh.
"""
import argparse
import json, sqlite3, sys, re, hashlib, os
from pathlib import Path
from datetime import datetime, timezone
from email.utils import getaddresses
from collections import Counter,defaultdict

def db(name):
    p=Path(name) if os.path.isabs(name) else Path.home()/'Library'/'Application Support'/name
    if not p.is_file(): raise SystemExit('Missing data store: '+str(p))
    try:
        conn=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=30)
        conn.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchall()  # opens lazily; probe it now
        return conn
    except sqlite3.OperationalError:
        # A WAL database whose app is not running has no -shm to attach to. With no pending -wal data,
        # reading the file as immutable is exact; with pending data it would be stale, so refuse.
        wal=p.with_name(p.name+'-wal')
        if wal.exists() and wal.stat().st_size: raise
        return sqlite3.connect(p.as_uri()+'?mode=ro&immutable=1',uri=True,timeout=30)
def digest(*v): return hashlib.sha256('\0'.join(v).encode()).hexdigest()[:32]
def dates(seconds): return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
def addresses(val):
    if not val: return []
    if val.startswith('['):
        ls=json.loads(val)
        return [p for x in ls for p in (addresses(x) if isinstance(x,str) else [(x.get('name',x.get('Name','')),x.get('address',x.get('Address',x.get('email',x.get('Email','')))))])]
    return getaddresses([val])
def handle_email(x): return x.strip().casefold()
def generic(x):
    return not x or '@' not in x or re.search(r'(^|[_.-])(?:no.?reply|do.?not.?reply|bounce|mailer.daemon|notifications?|newsletter|alerts?|support|billing|sales|hello|info|team|updates|marketing|orders|receipts?|info|service|nobody)(?:[+@_.-]|$)',x)
def standard(t,v):
    if t=='phone':
        s=re.sub(r'[^\d+]','',v)
        if s.startswith('+') and len(s)>=10: return 'tel:'+s
    if t=='email' and not generic(v): return 'email:'+handle_email(v)
    return ''
SERVICE_NAMES = {
    'discord': 'Discord', 'discordgo': 'Discord', 'gvoice': 'Google Voice',
    'googlechat': 'Google Chat', 'facebook': 'Facebook Messenger', 'instagram': 'Instagram DM',
    'imessage': 'iMessage', 'linkedin': 'LinkedIn', 'signal': 'Signal', 'telegram': 'Telegram',
    'twitter': 'X', 'whatsapp': 'WhatsApp', 'mattermost': 'Mattermost', 'bsky': 'Bluesky',
}


def beeper_service(account, platform=None):
    # Older and self-hosted bridges may have thread account IDs but no accounts table row.
    bridge = re.split(r'[._:-]', (account or '').lower().removeprefix('sh-'), maxsplit=1)[0]
    label = (platform or '').strip()
    return SERVICE_NAMES.get(label.casefold(), SERVICE_NAMES.get(bridge, label or bridge or 'Beeper'))


def beeper_exclusions(selectors):
    services, accounts = set(), set()
    for selector in selectors:
        kind, _, value = selector.partition(':')
        value = value.strip()
        if not value or kind not in ('service', 'account') or not value.isprintable() or len(value) > 250:
            raise ValueError('Use service:Name or account:ID, one per line')
        if kind == 'service':
            services.add(SERVICE_NAMES.get(value.casefold(), value).casefold())
        else:
            accounts.add(value)
    return lambda account, service: account in accounts or service.casefold() in services


def beeper_platforms(conn):
    return dict(conn.execute('SELECT accountID, platformName FROM accounts'))


def extract(start,end,beeper='BeeperTexts/index.db',godwit='Godwit/godwit.db', exclusions=(), email_exclusions=()):
    """godwit=None skips local mail entirely (mail then comes from another collector)."""
    result={'host':os.uname().nodename,'peers':{},'events':[],'coverage':{}}
    conn=db(beeper)
    a = beeper_platforms(conn)
    excluded = beeper_exclusions(exclusions)

    def platform(account):
        return beeper_service(account, a.get(account))

    roll=[]
    for k,n,first,last,distinct in conn.execute('''SELECT coalesce(t.accountID,''),count(*),min(m.timestamp),max(m.timestamp),count(DISTINCT m.roomID) FROM mx_room_messages m LEFT JOIN threads t ON t.threadID=m.roomID WHERE m.timestamp BETWEEN ? AND ? AND m.isDeleted=0 AND m.type IN ('TEXT','IMAGE','VIDEO','FILE','VOICE','STICKER','AUDIO','POLL') GROUP BY 1''',(start*1000,end*1000)):
        if excluded(k, platform(k)): continue
        roll.append({'key':k,'network':platform(k),'rows':n,'chats':distinct,'first':dates(first/1000),'last':dates(last/1000)})
    result['coverage']['beeper']=roll; result['coverage']['beeper_linked_accounts']=len(a)
    ids=defaultdict(set)
    for k,p,t,v in conn.execute("select account_id,participant_id,identifier_type,identifier from participant_identifiers where identifier_type in ('email','phone')"):
        if v:
            norm=standard(t,v)
            if norm: ids[(k,p)].add(norm)
    rooms={}
    for room,k,p,name,nick in conn.execute('''SELECT t.threadID,t.accountID,p.id,p.full_name,p.nickname FROM threads t JOIN participants p ON p.room_id=t.threadID WHERE json_extract(t.thread,'$.type')='single' AND t.accountID IS NOT NULL AND coalesce(p.is_self,0)=0 AND coalesce(p.is_network_bot,0)=0 AND coalesce(p.has_exited,0)=0'''):
        rooms.setdefault(room,[]).append((k,p,name or nick or ''))
    for room,msg,sender,ts,sent,echo in conn.execute('''SELECT m.roomID,m.eventID,m.senderContactID,m.timestamp,m.isSentByMe,m.echo_state FROM mx_room_messages m JOIN threads t ON t.threadID=m.roomID WHERE m.timestamp BETWEEN ? AND ? AND m.isDeleted=0 AND m.type IN ('TEXT','IMAGE','VIDEO','FILE','VOICE','STICKER','AUDIO','POLL') AND json_extract(t.thread,'$.type')='single' ''',(start*1000,end*1000)):
        peers=rooms.get(room,[])
        if len(peers)!=1 or (sent and echo and echo.lower() not in ('sent','success','delivered','complete','completed')): continue
        k,peer,name=peers[0]
        if excluded(k, platform(k)) or (not sent and peer!=sender): continue
        key='beeper:'+peer
        record=result['peers'].setdefault(key,{'names':[],'aliases':[]})
        if name and name not in record['names']: record['names'].append(name)
        for alias in sorted(ids.get((k,peer),[])):
            if alias not in record['aliases']: record['aliases'].append(alias)
        result['events'].append([digest('mx',msg),key,ts//1000,int(bool(sent)),platform(k)])
    conn.close()
    if godwit:
        excluded_mail = {handle_email(addr) for addr in email_exclusions}
        conn=db(godwit)
        own={handle_email(x[0]) for x in conn.execute('SELECT email FROM accounts UNION SELECT email FROM identities') if x[0]}
        stats=[]
        for addr,n,first,last in conn.execute('''SELECT a.email,count(m.id),min(m.date),max(m.date) FROM accounts a LEFT JOIN messages m ON m.account_id=a.id AND m.date BETWEEN ? AND ? GROUP BY a.id''',(start,end)):
            if addr and handle_email(addr) in excluded_mail: continue
            stats.append({'account':addr,'rows':n,'first':dates(first) if first else None,'last':dates(last) if last else None})
        result['coverage']['mail']=stats
        for local_id,mid,from_v,to_v,cc,ts,acct,inbox_role in conn.execute('''SELECT m.id,m.message_id,m.from_addr,m.to_addrs,m.cc_addrs,m.date,a.email,EXISTS(SELECT 1 FROM message_locations l JOIN folders f ON f.id=l.folder_id WHERE l.message_id=m.id AND f.role='sent') FROM messages m JOIN accounts a ON a.id=m.account_id WHERE m.date BETWEEN ? AND ? AND coalesce(list_unsubscribe,'')='' AND coalesce(list_unsubscribe_post,'')='' AND coalesce(list_id,'')='' AND lower(coalesce(precedence,'')) NOT IN ('bulk','list','junk') AND lower(coalesce(auto_submitted,'')) IN ('','no') AND NOT EXISTS(SELECT 1 FROM message_locations l JOIN folders f ON f.id=l.folder_id WHERE l.message_id=m.id AND f.role IN ('drafts','junk','trash'))''',(start,end)):
            if acct and handle_email(acct) in excluded_mail: continue
            fr=addresses(from_v); to=addresses(to_v)+addresses(cc)
            fr=[(n,handle_email(x)) for n,x in fr if x]; to=[(n,handle_email(x)) for n,x in to if x]
            if len(fr)!=1 or len({x for _,x in to})!=1: continue
            fn,fa=fr[0]; tn,ta=to[0]
            outbound=fa in own or inbox_role
            if outbound and ta not in own: name,addr=tn,ta
            elif not outbound and ta in own: name,addr=fn,fa
            else: continue
            if generic(addr): continue
            key='email:'+addr
            record=result['peers'].setdefault(key,{'names':[],'aliases':[key]})
            if name and name not in record['names']: record['names'].append(name)
            eid=digest('mail',mid.strip().casefold()) if mid and mid.strip() else digest('mail-local',acct,str(local_id),str(ts),result['host'])
            result['events'].append([eid,key,ts,int(bool(outbound)),'Email',acct])
        conn.close()
    else:
        result['coverage']['mail']=[]
    return result
if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('start',type=int); ap.add_argument('end',type=int)
    ap.add_argument('--beeper',default='BeeperTexts/index.db'); ap.add_argument('--godwit',default='Godwit/godwit.db'); ap.add_argument('--no-godwit',action='store_true')
    ap.add_argument('--exclude-beeper', action='append', default=[])
    ap.add_argument('--exclude-email', action='append', default=[])
    a=ap.parse_args()
    print(json.dumps(extract(a.start,a.end,a.beeper,None if a.no_godwit else a.godwit, a.exclude_beeper, a.exclude_email),ensure_ascii=False,separators=(',',':')))
