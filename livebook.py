"""Live 5-minute window finder + instant booker (football.com API, codes load on SportyBet too).

  python livebook.py              scan once, book one code with every live game's earliest open window
  python livebook.py --watch      keep scanning; rebook as soon as the set of open windows changes
  python livebook.py --scan       list only, no booking
Options:
  --market bookings|corners|goals   (default bookings = market 597 "5 minutes - Total Bookings")
  --side Under|Over  --line 0.5      (default Under 0.5)
  --minodds 1.05                     skip windows priced below this
  --earliest 1                       only windows starting at/after this minute (e.g. 1 = the 1-5 window)
  --latest 90                        only windows starting at/before this minute
  --maxwin 3                         only each game's first 3 windows that open
  --telegram                         also send each new code to the Telegram bot (--tgtest: test message)
  --every 5                          seconds between scans in --watch
One HTTP connection is kept open: about 0.3 s per scan, booking about 0.5 s.
"""
import sys, json, time, re, gzip, ssl, http.client

MARKETS = {'bookings': '597', 'corners': '582', 'goals': '110'}
HDR = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',
       'Accept': 'application/json', 'Accept-Encoding': 'gzip', 'clientid': 'web', 'operid': '2',
       'platform': 'web', 'Referer': 'https://www.football.com/ng/', 'Origin': 'https://www.football.com',
       'Connection': 'keep-alive'}


def arg(k, d):
    return sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d


MID = MARKETS[arg('--market', 'bookings')]
LINE = arg('--line', '0.5')
SIDE = f"{arg('--side', 'Under')} {LINE}"
MINODDS = float(arg('--minodds', '1.01'))
EARLIEST, LATEST = int(arg('--earliest', '0')), int(arg('--latest', '90'))


class Conn:
    def __init__(self, host='www.football.com'):
        self.host = host
        self.c = None

    def req(self, method, path, body=None):
        for attempt in range(3):
            try:
                if self.c is None:
                    self.c = http.client.HTTPSConnection(self.host, timeout=20, context=ssl.create_default_context())
                h = dict(HDR)
                if body is not None:
                    h['Content-Type'] = 'application/json'
                self.c.request(method, path, body=body, headers=h)
                r = self.c.getresponse()
                b = r.read()
                if r.getheader('Content-Encoding') == 'gzip':
                    b = gzip.decompress(b)
                return json.loads(b)
            except Exception:
                self.c = None
                if attempt == 2:
                    raise


C = Conn()


PENDING = []
LIVE_MIN = {}  # eventId -> current match minute, for every live game in the feed


def scan():
    global PENDING
    pend = []
    d = C.req('GET', f'/api/ng/factsCenter/liveOrPrematchEvents?sportId=sr%3Asport%3A1&marketId={MID}')['data']
    rows = []
    for t in d:
        for e in t['events']:
            try:
                LIVE_MIN[e['eventId']] = int(str(e.get('playedSeconds') or '0:0').split(':')[0])
            except ValueError:
                pass
            best = None
            for m in e.get('markets') or []:
                if str(m.get('id')) != MID or m.get('status') not in (0, 2):
                    continue
                sp = m.get('specifier') or ''
                mm = re.search(r'total=([\d.]+)\|from=(\d+)\|to=(\d+)', sp)
                if not mm or mm.group(1) != LINE:
                    continue
                fr, to = int(mm.group(2)), int(mm.group(3))
                if not (EARLIEST <= fr <= LATEST):
                    continue
                o = next((o for o in m.get('outcomes', []) if o.get('desc') == SIDE and o.get('odds')), None)
                if not o or float(o['odds']) < MINODDS:
                    continue
                try:
                    now_min = int(str(e.get('playedSeconds') or '0:0').split(':')[0])
                except ValueError:
                    now_min = 0
                if fr <= now_min and m.get('status') != 0:
                    continue  # window already running and not open: useless
                st = 'open' if m.get('status') == 0 and o.get('isActive', 1) == 1 else 'SUSP'
                if best is None or ((st != 'open'), fr) < ((best['state'] != 'open'), best['from']):
                    best = {'eid': e['eventId'], 'game': f"{e['homeTeamName']} v {e['awayTeamName']}", 'tour': t.get('name', ''),
                            'clock': e.get('playedSeconds') or '', 'score': e.get('setScore') or '', 'from': fr, 'win': f'{fr}-{to}',
                            'odds': float(o['odds']), 'state': 'open' if m.get('status') == 0 and o.get('isActive', 1) == 1 else 'SUSP',
                            'sel': {'eventId': e['eventId'], 'marketId': MID, 'specifier': sp, 'outcomeId': o['id']}}
            if best and best['state'] == 'open':
                rows.append(best)
            elif best:
                pend.append(best)
    PENDING = pend
    return rows


def book(rows):
    d = C.req('POST', '/api/ng/orders/share', body=json.dumps({'selections': [r['sel'] for r in rows]}))
    code = (d.get('data') or {}).get('shareCode')
    if not code:
        raise RuntimeError(d.get('message') or d)
    return code


def show(rows, code=None, secs=None):
    tot = 1.0
    for r in rows:
        tot *= r['odds']
    head = f"{time.strftime('%H:%M:%S')}  {len(rows)} game(s)  total odds {tot:.2f}"
    if code:
        head += f"   CODE: {code}"
    if secs is not None:
        head += f"   ({secs:.1f}s)"
    print(head, flush=True)
    for r in sorted(rows, key=lambda r: (r['from'], r['game'])):
        print(f"   {r['clock']:>6} {r['score']:>5}  {r['game'][:38]:38} {r['tour'][:24]:24} {r['win']:>6} {SIDE} @ {r['odds']:.2f} {r['state']}", flush=True)


# ---------- Telegram (token from env or the Windows user env var; never printed) ----------
import os, threading, html, urllib.request, urllib.parse
from pathlib import Path
CHATFILE = Path(__file__).with_name('tg_chat.json')


def _token():
    t = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not t and os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as k:
                t = winreg.QueryValueEx(k, 'TELEGRAM_BOT_TOKEN')[0]
        except OSError:
            t = None
    return t


def _chat(tok):
    c = os.environ.get('TELEGRAM_CHAT_ID')
    if c:
        return c
    st = Path(__file__).with_name('state') / 'state.json'  # chat saved by the alerts bot on GitHub
    if st.exists() and json.loads(st.read_text()).get('chat_id'):
        return json.loads(st.read_text())['chat_id']
    if CHATFILE.exists():
        return json.loads(CHATFILE.read_text())['chat_id']
    d = json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/getUpdates', timeout=20))
    for u in reversed(d.get('result', [])):
        ch = (u.get('message') or {}).get('chat') or {}
        if ch.get('type') == 'private':
            CHATFILE.write_text(json.dumps({'chat_id': ch['id']}))
            return ch['id']
    return None


def tg_send(text):
    def go():
        try:
            tok = _token()
            chat = tok and _chat(tok)
            if not chat:
                print('Telegram not set up (no token, or nobody has messaged the bot yet)', flush=True)
                return
            data = urllib.parse.urlencode({'chat_id': chat, 'text': text, 'parse_mode': 'HTML',
                                           'disable_web_page_preview': 'true'}).encode()
            urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data=data, timeout=20).read()
        except Exception as ex:  # never print the token
            print('Telegram send failed:', type(ex).__name__, flush=True)
    threading.Thread(target=go, daemon=True).start()


def tg_codes(rows, code, singles):
    q = html.escape
    tot = 1.0
    for r in rows:
        tot *= r['odds']
    head = f"🟢 <b>{len(rows)} window{'s' if len(rows) > 1 else ''} open</b>  ·  total @{tot:.2f}"
    lines = [head, f"🎟 {'Accumulator' if len(rows) > 1 else 'Code'}: <code>{q(code)}</code>", '']
    for r in sorted(rows, key=lambda r: (r['from'], r['game'])):
        s1 = singles.get((r['eid'], r['win']))
        lines.append(f"⚽ <b>{q(r['game'])}</b>  {q(r['clock'])}  {q(r['score'])}\n"
                     f"     Bookings {r['win']} min · {SIDE} @ {r['odds']:.2f}"
                     + (f"  ·  single <code>{q(s1)}</code>" if s1 else ''))
    lines.append('\n<i>Window closes ~4 min before it starts. Stake fast.</i>')
    tg_send('\n'.join(lines))


if __name__ == '__main__':
    TG = '--telegram' in sys.argv
    sent_wins = set()
    if '--tgtest' in sys.argv:
        tg_send('✅ <b>Live window bot connected.</b> Codes for each game\'s first windows will arrive here.')
        time.sleep(15)
        sys.exit()
    last = None
    last_pend = None
    MAXWIN = int(arg('--maxwin', '0'))  # 0 = no limit; else only each game's first N windows
    taken = {}  # eid -> windows already booked for that game
    booked_single = set()
    started_scan = False
    END = time.time() + float(arg('--hours', '0')) * 3600 if '--hours' in sys.argv else None
    if TG and '--hello' in sys.argv:
        tg_send(f"✅ <b>Live window bot started</b> on GitHub (runs until you cancel it in Actions). "
                f"Codes for each game's first {MAXWIN or 'all'} windows will arrive here.")
    while True:
        if END and time.time() > END:
            print('time limit reached', flush=True)
            if TG and '--nostopmsg' not in sys.argv:
                tg_send('⏹ Live window bot stopped (time limit). Start it again from GitHub Actions.')
                time.sleep(10)
            break
        t0 = time.time()
        try:
            rows = scan()
        except Exception as ex:
            print(time.strftime('%H:%M:%S'), 'scan failed:', ex, flush=True)
            rows = None
        if rows is not None and MAXWIN and not started_scan and "--chained" in sys.argv:
            # On (re)start, games already past minute 8 have had their early windows: skip them,
            # so a restart mid-match never sends that game's later windows.
            started_scan = True
            for eid, mn in LIVE_MIN.items():
                if mn >= 8:
                    taken[eid] = ['skip'] * MAXWIN
        if rows is not None and MAXWIN:
            def allowed(r):
                t = taken.get(r['eid'], [])
                return r['win'] in t or len(t) < MAXWIN
            rows = [r for r in rows if allowed(r)]
            PENDING[:] = [r for r in PENDING if allowed(r)]
            for r in rows:
                t = taken.setdefault(r['eid'], [])
                if r['win'] not in t:
                    t.append(r['win'])
        if rows is not None:
            key = tuple(sorted((r['eid'], r['win']) for r in rows))
            if '--scan' in sys.argv or not rows:
                if key != last or '--watch' not in sys.argv:
                    show(rows, secs=time.time() - t0)
                last = key
            elif key != last:
                try:
                    code = book(rows)
                except Exception as ex:
                    code = f'BOOK FAILED ({ex})'
                show(rows, code, time.time() - t0)
                singles = {}
                if len(rows) > 1 and '--nosingles' not in sys.argv:
                    for r in sorted(rows, key=lambda r: r['game']):
                        if (r['eid'], r['win']) in booked_single:
                            continue
                        booked_single.add((r['eid'], r['win']))
                        try:
                            c1 = book([r])
                        except Exception as ex:
                            c1 = f'FAILED ({ex})'
                        singles[(r['eid'], r['win'])] = c1
                        print(f"      single {c1}: {r['game']} {r['win']} @ {r['odds']:.2f}", flush=True)
                new = {(r['eid'], r['win']) for r in rows} - sent_wins
                if TG and new and not code.startswith('BOOK FAILED'):
                    sent_wins |= new
                    tg_codes(rows, code, singles)
                last = key
        pk = tuple(sorted((r['game'], r['win']) for r in PENDING))
        if pk != last_pend:
            if PENDING:
                print(time.strftime('%H:%M:%S'), 'WAITING (suspended, will book the second they open): ' +
                      '; '.join(f"{r['game']} {r['win']} @ {r['odds']:.2f}" for r in PENDING), flush=True)
            last_pend = pk
        if '--watch' not in sys.argv:
            break
        time.sleep(float(arg('--every', '5')))
