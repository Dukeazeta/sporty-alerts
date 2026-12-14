"""Scrape all active SportyBet NG pre-match markets in a time window into rows.json.

Usage:
    python rows_all.py '<YYYY-MM-DD HH:MM>' '<YYYY-MM-DD HH:MM>' [--sport soccer|basketball|tennis]

Optional env vars:
    SPORT=soccer|basketball|tennis  (same as --sport, default soccer)
    TOUR=<substring>                (filter tournament name)
"""
import concurrent.futures as cf
import glob
import json
import os
import subprocess
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sbt

SPORTS = {
    'soccer': ('sr:sport:1', '1', 14),
    'football': ('sr:sport:1', '1', 14),
    'basketball': ('sr:sport:2', '219', 8),
    'nba': ('sr:sport:2', '219', 8),
    'tennis': ('sr:sport:5', '186', 8),
}


def parse_args():
    args = sys.argv[1:]
    sport = os.environ.get('SPORT', 'soccer').lower()
    pos = []
    i = 0
    while i < len(args):
        if args[i] == '--sport' and i + 1 < len(args):
            sport = args[i + 1].lower()
            i += 2
        elif args[i].startswith('--sport='):
            sport = args[i].split('=', 1)[1].lower()
            i += 1
        else:
            pos.append(args[i])
            i += 1
    if len(pos) < 2:
        raise SystemExit("Usage: python rows_all.py '<t0>' '<t1>' [--sport soccer|basketball|tennis]")
    if sport not in SPORTS:
        raise SystemExit(f"Unknown sport '{sport}'. Choose from: soccer, basketball, tennis")
    canonical = 'soccer' if sport in ('soccer', 'football') else ('basketball' if sport in ('basketball', 'nba') else 'tennis')
    return pos[0], pos[1], canonical, SPORTS[sport]


def main():
    t0, t1, sport, (sid, list_mid, pages) = parse_args()
    a = time.mktime(time.strptime(t0, '%Y-%m-%d %H:%M'))
    b = time.mktime(time.strptime(t1, '%Y-%m-%d %H:%M'))
    enc_sid = urllib.parse.quote(sid, safe='')
    tour_filter = os.environ.get('TOUR', '')

    for old in glob.glob('p*.json'):
        try:
            os.remove(old)
        except OSError:
            pass

    def fetch_page(n):
        url = (
            f'https://www.sportybet.com/api/ng/factsCenter/pcUpcomingEvents'
            f'?sportId={enc_sid}&marketId={list_mid}&pageSize=100&pageNum={n}'
        )
        sbt.curl(url, f'p{n}.json')

    with cf.ThreadPoolExecutor(10) as ex:
        list(ex.map(fetch_page, range(1, pages + 1)))

    fx = {}
    for f in sorted(glob.glob('p*.json')):
        try:
            d = json.load(open(f, encoding='utf-8')).get('data') or {}
        except Exception:
            continue
        for t in d.get('tournaments', []):
            for e in t.get('events', []):
                st = e['estimateStartTime'] / 1000
                cat_name = e['sport']['category']['name']
                if (
                    a <= st <= b
                    and tour_filter in t['name']
                    and 'SRL' not in t['name']
                    and 'Simulated' not in cat_name
                    and 'eBasketball' not in t['name']
                    and 'Virtual' not in cat_name
                ):
                    fx[e['eventId']] = dict(
                        eid=e['eventId'],
                        t=st,
                        h=e['homeTeamName'],
                        a=e['awayTeamName'],
                        tour=t['name'],
                        cat=cat_name,
                        sport=sport,
                        sid=sid,
                    )

    os.makedirs('ev', exist_ok=True)

    def get_ev(o):
        f = 'ev/' + o['eid'].replace(':', '_') + '.json'
        subprocess.run(
            [
                'curl', '-s', '--compressed', '-m', '25', '--get',
                'https://www.sportybet.com/api/ng/factsCenter/event',
                '--data-urlencode', 'eventId=' + o['eid'],
                '--data-urlencode', 'productId=3',
                *sbt.SH, '-o', f,
            ],
            check=False,
        )

    with cf.ThreadPoolExecutor(8) as ex:
        list(ex.map(get_ev, fx.values()))

    rows = []
    for o in fx.values():
        try:
            e = json.load(open('ev/' + o['eid'].replace(':', '_') + '.json', encoding='utf-8'))['data']
        except Exception:
            continue
        for m in e.get('markets', []):
            if m.get('status', 0) != 0:
                continue
            for x in m.get('outcomes', []):
                if not x.get('odds') or x.get('isActive', 1) == 0:
                    continue
                rows.append(
                    dict(
                        o,
                        mid=str(m['id']),
                        spec=m.get('specifier', ''),
                        oid=x['id'],
                        desc=x['desc'],
                        mdesc=m.get('desc', ''),
                        odds=float(x['odds']),
                        p=float(x.get('probability') or 0),
                        form=None,
                    )
                )

    json.dump(rows, open('rows.json', 'w', encoding='utf-8'))
    print(f"[{sport}] {len(fx)} games, {len(rows)} rows")


if __name__ == '__main__':
    main()
