"""24/7 SportyBet alert scanner (reads the same Sporty API through football.com, which GitHub's servers can reach;
markets, odds and booking codes are shared with SportyBet) (runs on GitHub Actions every 15 minutes).

1. Misprices: SportyBet prices that beat Pinnacle's no-vig fair price by MIN_EDGE or more
   (direct Pinnacle match only, no unders / GG No). Each alert comes with a one-leg booking code.
2. Quirky markets: rare market types (on <=20% of big games, list in rare_markets.json) as they open on
   big games within 36h, highlighted specials with odds, and any market type never seen before.

Alerts go to Telegram. Secret: TELEGRAM_BOT_TOKEN (TELEGRAM_CHAT_ID optional: without it the bot
locks onto the first private chat that messaged it and keeps that in its saved state).
Local test without sending: python alert.py --dry
"""
import concurrent.futures as cf
import html
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sbt  # noqa: E402

STATE = os.path.join(HERE, 'state', 'state.json')
WORK = os.path.join(HERE, 'work')
DRY = '--dry' in sys.argv

MIN_EDGE = float(os.environ.get('MIN_EDGE', '0.05'))      # 5%+
SUSPECT_EDGE = 0.20                                       # flag as "double check" above this
MAX_ODDS = float(os.environ.get('MAX_ODDS', '15'))
HOURS_AHEAD = float(os.environ.get('HOURS_AHEAD', '6'))   # misprice window
QUIRKY_HOURS = float(os.environ.get('QUIRKY_HOURS', '36'))  # quirky markets appear ~1 day early
SPORTS = [s for s in os.environ.get('SPORTS', 'soccer,basketball,tennis').split(',') if s]

# Special markets worth an alert whenever they show up on a game.
WATCH = {
    '800508': 'Both Teams to Receive a Card',
    '900311': 'Booking Points 1X2',
    '900309': '1st Half Home Team Exact Corners',
    '900310': '1st Half Away Team Exact Corners',
}
# Live-style copies that sit in the live feed before kickoff; not interesting.
LIVE_NOISE = {'7', '61', '900028', '900034', '900035', '900039', '900053', '900054', '900055',
              '900058', '900059', '900060'}
SKIP_WATCH = {'800825'}  # Both Teams 2+ Cards: user said not for now

MAJOR = ('Premier League', 'LaLiga', 'Serie A', 'Bundesliga', 'Ligue 1', 'Eredivisie', 'Liga Portugal',
         'Champions League', 'Europa League', 'Conference League', 'FA Cup', 'EFL Cup', 'Copa del Rey',
         'Coppa Italia', 'DFB', 'Coupe de France', 'Liga MX', 'Super Lig', 'Saudi', 'MLS', 'Championship')
MAJOR_CATS = ('England', 'Spain', 'Italy', 'Germany', 'France', 'Netherlands', 'Portugal', 'International',
              'International Clubs', 'Mexico', 'Turkey', 'Saudi Arabia', 'USA')

ST = {}

SPORT_ICON = {'soccer': '⚽', 'basketball': '🏀', 'tennis': '🎾'}


def e(x):
    return html.escape(str(x), quote=False)


WAT = 3600  # Lagos is UTC+1, no DST


def wat(ts, fmt='%a %H:%M'):
    return time.strftime(fmt, time.gmtime(ts + WAT))


def load_state():
    try:
        return json.load(open(STATE, encoding='utf-8'))
    except Exception:
        return {'sent': {}, 'known_mids': [], 'watch_sent': {}, 'last_ok': 0, 'errors': 0}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    now = time.time()
    st['sent'] = {k: v for k, v in st['sent'].items() if now - v < 3 * 86400}
    st['watch_sent'] = {k: v for k, v in st['watch_sent'].items() if now - v < 4 * 86400}
    json.dump(st, open(STATE, 'w', encoding='utf-8'))


def tg(text):
    if DRY:
        print('----- TELEGRAM (dry) -----\n' + text + '\n')
        return
    tok = os.environ.get('TELEGRAM_BOT_TOKEN')
    chat = os.environ.get('TELEGRAM_CHAT_ID') or ST.get('chat_id')
    if tok and not chat:
        # First run after setup: lock onto the first private chat that messaged the bot.
        # (Never printed: Actions logs are public.)
        try:
            d = json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/getUpdates', timeout=30))
            for u in d.get('result', []):
                c = (u.get('message') or {}).get('chat') or {}
                if c.get('type') == 'private':
                    chat = ST['chat_id'] = c['id']
                    break
        except Exception as ex:
            print('Telegram getUpdates failed:', type(ex).__name__)
    if not tok or not chat:
        print('Telegram not set up yet (token missing, or nobody has messaged the bot); message not sent.')
        return
    chunks, cur = [], ''
    for para in text.split('\n\n'):
        if cur and len(cur) + len(para) + 2 > 3800:
            chunks.append(cur)
            cur = para
        else:
            cur = cur + '\n\n' + para if cur else para
    chunks.append(cur)
    for chunk in chunks:
        data = urllib.parse.urlencode({'chat_id': chat, 'text': chunk, 'parse_mode': 'HTML',
                                       'disable_web_page_preview': 'true'}).encode()
        try:
            urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/sendMessage', data, timeout=30)
        except Exception as ex:  # never print the token
            print('Telegram send failed:', type(ex).__name__)


def get_json(url):
    out = sbt.curl(url)
    return json.loads(out)


# ---------------- misprices ----------------
def scan_misprices(sport, t0, t1):
    d = os.path.join(WORK, sport)
    os.makedirs(d, exist_ok=True)
    fmt = '%Y-%m-%d %H:%M'
    a = time.strftime(fmt, time.localtime(t0))
    b = time.strftime(fmt, time.localtime(t1))
    py = sys.executable
    r1 = subprocess.run([py, os.path.join(HERE, 'rows_all.py'), a, b, '--sport', sport],
                        cwd=d, capture_output=True, text=True, timeout=900)
    print(r1.stdout.strip()[-300:], r1.stderr.strip()[-300:])
    rows = os.path.join(d, 'rows.json')
    if not os.path.exists(rows) or os.path.getsize(rows) < 10:
        return []
    r2 = subprocess.run([py, os.path.join(HERE, 'pinx.py'), rows, '1.0', '--sport', sport],
                        cwd=d, capture_output=True, text=True, timeout=900)
    print(r2.stdout.strip().splitlines()[0] if r2.stdout.strip() else '', r2.stderr.strip()[-300:])
    try:
        res = json.load(open(os.path.join(d, 'pinx_out.json'), encoding='utf-8'))
    except Exception:
        return []
    hits = []
    for x in res:
        if x.get('src') != 'direct' or x['ev'] < 1 + MIN_EDGE or x['odds'] > MAX_ODDS:
            continue
        desc = x['desc']
        if 'Under' in desc or (x['mid'] in ('29', '192', '193') and desc == 'No'):
            continue
        if x['t'] < time.time() + 300:
            continue
        hits.append(x)
    return hits


def misprice_msgs(st):
    now = time.time()
    msgs = []
    for sport in SPORTS:
        try:
            hits = scan_misprices(sport, now + 600, now + HOURS_AHEAD * 3600)
        except Exception as ex:
            print('misprice scan failed', sport, ex)
            continue
        for x in hits:
            key = f"{x['eid']}|{x['mid']}|{x.get('spec', '')}|{x['oid']}"
            prev = st['sent'].get(key)
            if prev:
                continue
            try:
                code = sbt.book([dict(eventId=x['eid'], marketId=x['mid'],
                                      specifier=x.get('spec') or '', outcomeId=x['oid'])])
            except Exception:
                code = ''
            edge = (x['ev'] - 1) * 100
            warn = '\n\n⚠️ <i>Edge looks too big. Double check the game and line first.</i>' if edge >= SUSPECT_EDGE * 100 else ''
            code_line = f"🎟 Code: <code>{e(code)}</code>" if code else '🎟 Code: booking failed'
            msgs.append(
                f"🔥 <b>MISPRICE {edge:+.1f}%</b>  {SPORT_ICON.get(sport, '')}\n\n"
                f"<b>{e(x['h'])} v {e(x['a'])}</b>\n"
                f"{e(x['tour'])} · {wat(x['t'])}\n\n"
                f"Pick: <b>{e(x['mdesc'])}: {e(x['desc'])}</b>\n"
                f"Odds: <b>{x['odds']:.2f}</b>  (fair {x.get('fair_odds') or '-'}, {x['fair'] * 100:.0f}% win)\n"
                f"{code_line}{warn}")
            st['sent'][key] = now
    return msgs


# ---------------- quirky markets ----------------
def upcoming_soccer(hours):
    now = time.time()
    ev = {}

    def page(p):
        try:
            return get_json('https://www.football.com/api/ng/factsCenter/pcUpcomingEvents'
                            f'?sportId=sr%3Asport%3A1&marketId=1&pageSize=100&pageNum={p}')['data']['tournaments']
        except Exception:
            return []
    with cf.ThreadPoolExecutor(8) as ex:
        for d in ex.map(page, range(1, 40)):
            for t in d:
                for ev_ in t['events']:
                    st = ev_['estimateStartTime'] / 1000
                    cat = ev_.get('sport', {}).get('category', {}).get('name', '')
                    major = any(k in t['name'] for k in MAJOR) and (any(c in cat for c in MAJOR_CATS) or 'UEFA' in t['name'])
                    if (now + 300 < st < now + hours * 3600 and major and 'Simulated' not in cat
                            and 'SRL' not in t['name'] and 'Women' not in t['name'] and 'U21' not in t['name']):
                        ev[ev_['eventId']] = dict(eid=ev_['eventId'], h=ev_['homeTeamName'], a=ev_['awayTeamName'],
                                                tour=t['name'], cat=cat, t=st)
    return list(ev.values())


RARE = json.load(open(os.path.join(HERE, 'rare_markets.json'), encoding='utf-8'))['rare']
CATS = [('Cards', ('Card', 'Booking', 'Sending Off', 'Sent Off')), ('Saves', ('Save',)),
        ('Throw-ins', ('Throw',)), ('Goal kicks', ('Goal Kick',)), ('Posts/crossbars', ('Post',)),
        ('Tackles', ('Tackle',)), ('Subs', ('Substitut',)), ('Offsides', ('Offside',)),
        ('Fouls', ('Foul',)), ('Shots', ('Shot',)), ('Corners', ('Corner',)),
        ('Scorer combos', ('Goalscorer &',)), ('Player duels', ('Most ',)),
        ('Goal type', ('Header', 'Free-Kick', 'Outside', 'left foot', 'right foot', 'Penalty')),
        ('Player props', ('Player', 'To Score', 'to score', 'Assist', 'Passes'))]


def cat_of(name):
    for c, keys in CATS:
        if any(k in name for k in keys):
            return c
    return 'Other'


def quirky_msgs(st):
    """Rare markets (on <=20% of big games, see rare_markets.json) as they open, one digest per run."""
    games = upcoming_soccer(QUIRKY_HOURS)
    print('quirky scan games', len(games))
    known = set(st['known_mids'])
    first_run = not known
    new_types = {}
    blocks = []

    def feeds(g):
        ms = []
        for pid in (1, 3):
            try:
                d = get_json('https://www.football.com/api/ng/factsCenter/event?eventId='
                             + urllib.parse.quote(g['eid']) + f'&productId={pid}')['data']
                ms += [(pid, m) for m in d.get('markets', []) or []]
            except Exception:
                pass
        return g, ms
    with cf.ThreadPoolExecutor(6) as ex:
        for g, ms in sorted(ex.map(feeds, games), key=lambda x: x[0]['t']):
            fresh = {}
            for pid, m in ms:
                mid = str(m['id'])
                name = (m.get('desc') or m.get('name') or '').strip()
                if mid not in known and mid not in LIVE_NOISE:
                    new_types.setdefault(mid, (name, g, pid))
                known.add(mid)
                if (mid in RARE or mid in WATCH) and mid not in SKIP_WATCH and mid not in LIVE_NOISE:
                    wk = f"{g['eid']}|{mid}"
                    if wk not in st['watch_sent'] and mid not in fresh:
                        fresh[mid] = (name, m)
            if not fresh:
                continue
            for mid in fresh:
                st['watch_sent'][f"{g['eid']}|{mid}"] = time.time()
            by = {}
            for mid, (name, m) in fresh.items():
                by.setdefault(cat_of(name), []).append(name)
            lines = [f"<b>{e(g['h'])} v {e(g['a'])}</b>", f"{e(g['tour'])} · {wat(g['t'])} · {len(fresh)} rare markets"]
            for mid, (name, m) in fresh.items():
                if mid in WATCH:
                    outs = ', '.join(f"{o['desc']} {o.get('odds')}" for o in m.get('outcomes', [])[:4] if o.get('odds'))
                    lines.append(f"⭐ {e(name)}: <b>{e(outs)}</b>")
            lines.append(' · '.join(f"{c} {len(set(n))}" for c, n in sorted(by.items(), key=lambda kv: -len(kv[1]))))
            odd = [n for c, ns in by.items() if c in ('Other', 'Goal type', 'Scorer combos', 'Subs', 'Saves') for n in ns]
            if odd:
                lines.append('<i>e.g. ' + e('; '.join(sorted(set(odd))[:5])) + '</i>')
            blocks.append('\n'.join(lines))
    # pre-match files from the misprice scan also feed the new-type detector
    import glob
    for f in glob.glob(os.path.join(WORK, '*', 'ev', '*.json')):
        try:
            d = json.load(open(f, encoding='utf-8'))['data']
        except Exception:
            continue
        g = dict(eid=d.get('eventId'), h=d.get('homeTeamName', ''), a=d.get('awayTeamName', ''),
                 t=(d.get('estimateStartTime') or 0) / 1000, tour='')
        for m in d.get('markets', []) or []:
            mid = str(m['id'])
            if mid not in known and mid not in LIVE_NOISE:
                new_types.setdefault(mid, (m.get('desc') or '', g, 3))
            known.add(mid)
    st['known_mids'] = sorted(known)
    msgs = []
    if first_run:
        msgs.append(f"✅ <b>Alert bot is live</b>\nLearned {len(known)} SportyBet market types. Any new type gets flagged.")
    elif new_types:
        lines = [f"• <b>{e(name)}</b> (id {mid}, {'live' if pid == 1 else 'pre-match'} feed)\n"
                 f"  {e(g['h'])} v {e(g['a'])} · {wat(g['t'])}" for mid, (name, g, pid) in new_types.items()]
        msgs.append('🆕 <b>NEW MARKET TYPE</b>\n\n' + '\n'.join(lines))
    if blocks:
        msgs.append(f'🃏 <b>QUIRKY MARKETS OPEN</b> ({len(blocks)} game{"s" if len(blocks) > 1 else ""})\n\n' + '\n\n'.join(blocks))
    return msgs


def health(st, ok):
    now = time.time()
    if ok:
        if st.get('errors', 0) >= 3:
            tg('✅ <b>Alert bot recovered</b>, scanning again.')
        st['errors'] = 0
        st['last_ok'] = now
        day = wat(now, '%Y-%m-%d')
        if wat(now, '%H') == '08' and st.get('hb_day') != day:
            tg(f"☀️ <b>Alert bot alive</b>\n{len(st['known_mids'])} market types known · "
               f"{len(st['sent'])} misprices alerted in the last 3 days")
            st['hb_day'] = day
    else:
        st['errors'] = st.get('errors', 0) + 1
        if st['errors'] == 3:
            tg('⚠️ <b>Alert bot problem</b>\nSportyBet or Pinnacle failed 3 runs in a row. It keeps trying.')


def main():
    if '--chatid' in sys.argv:
        tok = os.environ.get('TELEGRAM_BOT_TOKEN')
        d = json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{tok}/getUpdates', timeout=30))
        for u in d.get('result', []):
            c = (u.get('message') or {}).get('chat') or {}
            if c:
                print('chat id:', c.get('id'), c.get('first_name') or c.get('title'))
        return
    st = load_state()
    ST.update(st)
    if '--sample' in sys.argv:
        # Formatting preview: real quirky digest (dedupe ignored) + a labelled example misprice.
        tmp = dict(st, watch_sent={}, known_mids=st['known_mids'] or ['x'])
        q = [m for m in quirky_msgs(tmp) if 'QUIRKY' in m]
        if q:
            tg('🧪 <i>Format preview, real data:</i>\n\n' + q[0])
        tg("🧪 <i>Format preview, made-up example:</i>\n\n"
           "🔥 <b>MISPRICE +6.4%</b>  ⚽\n\n<b>Hull City v Tottenham</b>\nPremier League · Mon 21:00\n\n"
           "Pick: <b>1X2: Draw</b>\nOdds: <b>3.90</b>  (fair 3.67, 27% win)\n🎟 Code: <code>ABC123</code>")
        if ST.get('chat_id'):
            st['chat_id'] = ST['chat_id']
            save_state(st)
        return
    ok = True
    msgs = []
    try:
        get_json('https://www.football.com/api/ng/factsCenter/pcUpcomingEvents'
                 '?sportId=sr%3Asport%3A1&marketId=1&pageSize=1&pageNum=1')['data']['tournaments']
    except Exception as ex:
        print('health check failed:', ex)
        ok = False
    if ok:
        msgs += misprice_msgs(st)
        try:
            msgs += quirky_msgs(st)
        except Exception as ex:
            print('quirky failed', ex)
    for m in msgs:
        tg(m)
    health(st, ok)
    if ST.get('chat_id'):
        st['chat_id'] = ST['chat_id']
    # Until Telegram works, keep nothing as "already sent", so the first real run sends everything.
    if DRY or ST.get('chat_id') or os.environ.get('TELEGRAM_CHAT_ID'):
        save_state(st)
    print(f'done: {len(msgs)} message(s)')


if __name__ == '__main__':
    main()
