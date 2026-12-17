"""Market hunter for one competition (default: UEFA Conference League).

Every cycle it reads every market on every game of that competition (pre-match and live)
from football.com (same API and codes as SportyBet), then:

  1. TARGETS: when a hunted option is on offer, it books ONE code with that option on every
     game that has it and sends it to Telegram. It rebooks and resends when more games get it.
       - Sending Off: No          (no team gets a red card, full match)
       - 1st Half Sending Off: No
       - any 1X2 for the first N minutes (window starting at minute 1): Draw
       - any red-card market for a time window: No
       - live 5/10/15-minute bookings windows, Under 1.5 (a red card counts 2, so it loses
         on any red in that window; it also loses on two yellows): each game's next window
  2. NEW MARKETS: any market type that was not on these games when the hunt started is sent
     to Telegram (name, how many games, sample prices), so new tricky options are never missed.

  python hunt.py --hours 5.8 [--comp "Conference League"] [--every 15] [--telegram] [--hello]
"""
import json, re, sys, time, urllib.parse
from livebook import Conn, tg_send, arg
import html

COMP = arg('--comp', 'Conference League')
EVERY = float(arg('--every', '15'))
HOURS = float(arg('--hours', '5.8'))
TG = '--telegram' in sys.argv
C = Conn()
q = html.escape


def say(text):
    print(re.sub('<[^>]+>', '', text), flush=True)
    if TG:
        tg_send(text)


def games():
    out = {}
    for p in range(1, 15):
        try:
            d = C.req('GET', '/api/ng/factsCenter/pcUpcomingEvents?sportId=sr%3Asport%3A1&marketId=1'
                             f'&pageSize=100&pageNum={p}&todayGames=false&timeline=48')['data']['tournaments']
        except Exception:
            break
        if not d:
            break
        for t in d:
            if COMP.lower() in t['name'].lower():
                for e in t['events']:
                    out[e['eventId']] = dict(eid=e['eventId'], t=e['estimateStartTime'] / 1000,
                                             g=f"{e['homeTeamName']} v {e['awayTeamName']}")
    return out


def markets(eid, prod):
    try:
        d = C.req('GET', '/api/ng/factsCenter/event?eventId=' + urllib.parse.quote(eid) + f'&productId={prod}')
        return (d.get('data') or {}).get('markets') or []
    except Exception:
        return []


def target(m):
    """Return (label, outcome desc) if this market is one we hunt, else None."""
    mid, desc, sp = str(m.get('id')), (m.get('desc') or m.get('name') or ''), m.get('specifier') or ''
    w = re.search(r'from=(\d+)\|to=(\d+)', sp)
    if re.search(r'sending|red card', desc, re.I) and w:
        return f'No red card {w.group(1)}-{w.group(2)} min', 'No'
    if mid in ('597', '592', '587') and w and re.search(r'total=1\.5', sp):
        return 'WINDOW Under 1.5 bookings (no red card in window)', 'Under 1.5'
    if mid == '146':
        return 'No red card (full match)', 'No'
    if mid == '159':
        return 'No red card (1st half)', 'No'
    if mid == '900069' or (re.search(r'1X2', desc) and re.search(r'(from=1\||minute=)', sp)):
        mm = re.search(r'to=(\d+)', sp) or re.search(r'minute=(\d+)', sp)
        n = mm.group(1) if mm else '?'
        return f'Draw in first {n} minutes', 'Draw'
    return None


def main():
    end = time.time() + HOURS * 3600
    G = games()
    if not G:
        say(f'⚠️ Hunter: no <b>{q(COMP)}</b> games found in the next 48 h.')
        return
    import os
    os.makedirs('state', exist_ok=True)
    SP = 'state/hunt.json'
    try:
        st = json.load(open(SP)).get(COMP, {})
    except Exception:
        st = {}
    baseline = set(st['baseline']) if st.get('baseline') else None
    booked = {tuple(k.split('||', 1)): frozenset(tuple(x) for x in v) for k, v in st.get('booked', {}).items()}
    if baseline:
        print('restored baseline', len(baseline), 'and', len(booked), 'booked codes', flush=True)

    def save():
        try:
            allst = json.load(open(SP))
        except Exception:
            allst = {}
        allst[COMP] = {'baseline': sorted(baseline or []),
                       'booked': {'||'.join(k): sorted(list(x) for x in v) for k, v in booked.items()}}
        json.dump(allst, open(SP, 'w'))
    last_list = time.time()
    if '--hello' in sys.argv:
        say(f'🔎 <b>Hunter started</b> on {len(G)} {q(COMP)} games. Hunting: no red card, '
            f'1st-half no red card, draw in first N minutes. New market types will be reported too.')
    while time.time() < end:
        now = time.time()
        if now - last_list > 600:
            G.update(games())
            last_list = now
        seen, names, hits = {}, {}, {}
        for e in G.values():
            if now > e['t'] + 2.5 * 3600:
                continue  # finished
            prods = (1,) if now > e['t'] else (3, 1)
            for prod in prods:
                for m in markets(e['eid'], prod):
                    mid = str(m.get('id'))
                    names[mid] = m.get('desc') or m.get('name') or mid
                    seen.setdefault(mid, set()).add(e['eid'])
                    tg = target(m)
                    if not tg or m.get('status') not in (0, None):
                        continue
                    o = next((o for o in m.get('outcomes', []) if o.get('desc') == tg[1]
                              and o.get('odds') and o.get('isActive', 1) == 1), None)
                    if o:
                        key = (tg[0], m.get('specifier') or '') if tg[0].startswith('Draw') else (tg[0], '')
                        if tg[0].startswith('WINDOW'):
                            fr = int(re.search(r'from=(\d+)', m['specifier']).group(1))
                            old = hits.get(key, {}).get(e['eid'])
                            if old and old['from'] <= fr:
                                continue
                        else:
                            fr = 0
                        hits.setdefault(key, {})[e['eid']] = dict(**{'from': fr}, win=re.sub(r'.*from=(\d+)\|to=(\d+).*', r'\1-\2', m.get('specifier') or ''),
                            g=e['g'], odds=float(o['odds']),
                            sel={k: v for k, v in dict(eventId=e['eid'], marketId=mid, specifier=m.get('specifier'),
                                                          outcomeId=o['id']).items() if v})
        if baseline is None:
            baseline = set(seen)
            save()
            print(time.strftime('%H:%M:%S'), 'baseline', len(baseline), 'market types', flush=True)
        else:
            new = sorted(set(seen) - baseline, key=lambda m: -len(seen[m]))
            if new:
                baseline.update(new)
                save()
                for i in range(0, len(new), 40):
                    say(f'🆕 <b>{len(new)} new option(s) on {q(COMP)}</b>\n' + '\n'.join(
                        f'• {q(names[m])} (id {m}) on {len(seen[m])} game(s)' for m in new[i:i + 40]))
        for key, legs in hits.items():
            ids = frozenset((k, l['from']) for k, l in legs.items())
            if booked.get(key) == ids or (key in booked and ids <= booked[key]):
                continue
            try:
                d = C.req('POST', '/api/ng/orders/share',
                          body=json.dumps({'selections': [l['sel'] for l in legs.values()]}))
                code = (d.get('data') or {}).get('shareCode')
            except Exception as ex:
                code = None
                print('book failed', ex, flush=True)
            if not code:
                continue
            booked[key] = ids
            save()
            tot = 1.0
            for l in legs.values():
                tot *= l['odds']
            lines = [f"🎯 <b>{q(key[0])}</b> · {len(legs)} game(s) · total @{tot:.2f}",
                     f"🎟 Code: <code>{q(code)}</code>", '']
            lines += [f"⚽ {q(l['g'])}" + (f" · {l['win']} min" if key[0].startswith('WINDOW') else '') + f" @ {l['odds']:.2f}" for l in sorted(legs.values(), key=lambda l: l['g'])]
            say('\n'.join(lines))
        time.sleep(EVERY if not any(time.time() > e['t'] for e in G.values()) else 3)
    print('time limit reached', flush=True)


if __name__ == '__main__':
    main()
