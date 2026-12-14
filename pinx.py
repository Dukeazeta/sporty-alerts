"""Compare SportyBet prices against Pinnacle's no-margin ("fair") prices.

Supports Soccer (FT, 1H, Corners, 1H-Corners, Bookings),
Basketball (FT incl. OT + 1st Half), and Tennis (Match Sets + Games + 1st Set).

Usage:
    python pinx.py <sportybet rows.json> [min_ev] [--sport soccer|basketball|tennis] [--no-unders] [--cached] [--all]

    min_ev       Minimum EV to print (default 1.00, e.g. 1.02 for +2% edge).
    --sport      Override sport detection (auto-detected from rows.json by default).
    --no-unders  Hide Under / GG No selections from printed report (still saved in pinx_out.json).
    --cached     Reuse existing pin_mu.json / pin_mk.json in the folder instead of fetching live.
    --all        Also print Poisson model-priced +EV legs (soccer only; default prints direct Pinnacle only).

Writes pinx_out.json next to rows.json (full list of priced selections, backward-compatible).
EV = expected return on a 1-unit stake if Pinnacle's devigged price is fair.
EV > 1.00 means SportyBet is paying more than Pinnacle's fair price.
"""
import datetime
import difflib
import json
import math
import os
import re
import subprocess
import sys
import unicodedata

PIN_SPORT_ID = {
    'soccer': 29,
    'basketball': 4,
    'tennis': 33,
}

SB_BONUS_FACTOR = {
    'soccer': 0.60,
    'basketball': 1.00,
    'tennis': 1.00,
}

STOP = {
    'fc', 'sc', 'cf', 'afc', 'ac', 'fk', 'sk', 'cd', 'ud', 'sv', 'vfl', 'vfb', 'bk', 'if', 'ss',
    'bc', 'kk', 'cb', 'kb', 'baskets', 'basket', 'basketball', 'pallacanestro', 'baloncesto',
    'calcio', 'club', 'de', 'the', 'town', 'city', 'united', 'utd', 'athletic', 'sporting', '1898',
    '1907', '1911', '1909', 'istanbul', 'munich', 'genoa', 'kerkrade', 'cp', 'sd', 'as', 'us',
}

CUP_OR_MINOR_TOKENS = (
    'u18', 'u19', 'u20', 'u21', 'u23', 'youth', 'women', 'primavera', 'reserve', 'amateur',
    'premier league cup', 'efl trophy', 'international cup', 'federation cup', 'srl',
    'tercera', 'northern premier', 'national league north', 'national league south',
    'itf ', 'utr ', 'doubles', 'w15', 'w25', 'w35', 'w50', 'm15', 'm25', 'pro series',
)


def strip_accents(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))


def get_pin(sport_id, path, out, cached=False):
    if not (cached and os.path.exists(out)):
        url = f'https://guest.api.arcadia.pinnacle.com/0.1/sports/{sport_id}/{path}'
        subprocess.run(['curl', '-s', '-m', '90', url, '-o', out], check=True)
    return json.load(open(out, encoding='utf-8'))


def dec(american):
    return 1 + (american / 100 if american > 0 else 100 / -american)


def devig(odds):
    """Power-method devig: solves sum((1/o)^k) = 1 for k >= 1.
    Matches proportional devig on balanced lines and removes favorite-longshot bias on big underdogs."""
    inv = [1.0 / o for o in odds]
    s = sum(inv)
    if s <= 1.0:
        return [x / s for x in inv]
    lo, hi = 1.0, 20.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if sum(x ** mid for x in inv) > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2
    return [x ** k for x in inv]


def norm(n):
    n = strip_accents(n).lower().replace('´', "'")
    n = re.sub(r'\((corners|bookings|games|sets)\)', '', n)
    n = re.sub(r'[^a-z0-9 ]', ' ', n)
    tokens = n.split()
    kept = [x for x in tokens if x not in STOP]
    return ' '.join(kept) if kept else ' '.join(tokens)


def sim_team(a, b):
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na in nb or nb in na:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def parse_person(name):
    """Return (full_norm, surname, first_initial) for tennis player names like 'Ghibaudo, Antoine' or 'Antoine Ghibaudo'."""
    s = strip_accents(name).lower().replace('´', "'")
    s = re.sub(r'\((games|sets)\)', '', s).strip()
    if ',' in s:
        parts = [p.strip() for p in s.split(',', 1)]
        last_toks = re.sub(r'[^a-z0-9 ]', ' ', parts[0]).split()
        first_toks = re.sub(r'[^a-z0-9 ]', ' ', parts[1]).split()
        surname = ' '.join(last_toks)
        first_init = first_toks[0][0] if first_toks else ''
        full = ' '.join(first_toks + last_toks)
        return full, surname, first_init
    toks = re.sub(r'[^a-z0-9 ]', ' ', s).split()
    if not toks:
        return '', '', ''
    if len(toks) == 1:
        return toks[0], toks[0], ''
    return ' '.join(toks), toks[-1], toks[0][0]


def sim_person(a, b):
    if '/' in a or '/' in b:
        pa = [p.strip() for p in a.split('/')]
        pb = [p.strip() for p in b.split('/')]
        if len(pa) == 2 and len(pb) == 2:
            s1 = (sim_person(pa[0], pb[0]) + sim_person(pa[1], pb[1])) / 2
            s2 = (sim_person(pa[0], pb[1]) + sim_person(pa[1], pb[0])) / 2
            return max(s1, s2)
    fa, la, ia = parse_person(a)
    fb, lb, ib = parse_person(b)
    if not fa or not fb:
        return 0.0
    if fa == fb:
        return 1.0
    # Compare surnames (including multi-word surnames like "Berge Nourescu" vs last word)
    la_words = la.split()
    lb_words = lb.split()
    last_sim = difflib.SequenceMatcher(None, la, lb).ratio()
    if la_words and lb_words:
        if any(w in lb_words for w in la_words if len(w) >= 4):
            last_sim = max(last_sim, 0.92)
    full_sim = difflib.SequenceMatcher(None, fa, fb).ratio()
    if last_sim >= 0.88:
        if ia and ib and ia == ib:
            return 0.96
        if not ia or not ib:
            return 0.85
        # Same surname but clearly different first initial (e.g. brothers) -> penalize
        return min(full_sim, 0.65)
    return full_sim


def pois(l, k):
    return math.exp(-l) * l ** k / math.factorial(k)


def grid(lh, la, n=13):
    return [[pois(lh, i) * pois(la, j) for j in range(n)] for i in range(n)]


def fit(pH, pA, line, pOver):
    """Find home/away goal rates matching Pinnacle's fair home win, away win and over on a .5 total line."""
    def score(lh, la):
        g = grid(lh, la, 13)
        h = sum(g[a][b] for a in range(13) for b in range(13) if a > b)
        aw = sum(g[a][b] for a in range(13) for b in range(13) if a < b)
        err = (h - pH) ** 2 + (aw - pA) ** 2
        if line is not None:
            o = sum(g[a][b] for a in range(13) for b in range(13) if a + b > line)
            err += (o - pOver) ** 2
        return err

    best = min((score(i / 10, j / 10), i / 10, j / 10) for i in range(2, 50, 2) for j in range(2, 50, 2))
    _, lh, la = best
    for step in (0.05, 0.01):
        improved = True
        while improved:
            improved = False
            for dh, da in ((step, 0), (-step, 0), (0, step), (0, -step)):
                nh, na = lh + dh, la + da
                if not (0.05 < nh < 6 and 0.05 < na < 6):
                    continue
                e = score(nh, na)
                if e < best[0]:
                    best, lh, la, improved = (e, nh, na), nh, na, True
    return lh, la


def is_half_line(v):
    return v is not None and abs((v % 1) - 0.5) < 1e-9


def parse_spec(s):
    out = {}
    if not s:
        return out
    for part in s.split('|'):
        if '=' in part:
            k, v = part.split('=', 1)
            out[k.strip()] = v.strip()
    return out


def spec_float(sd, key):
    v = sd.get(key)
    if v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def store_market(x, pr, ml_key, tot_d, spr_d, tt_d, g, two_way_ml=False):
    t = x['type']
    if t == 'moneyline':
        if not two_way_ml and {'home', 'away', 'draw'} <= set(pr):
            g[ml_key] = devig([dec(pr[k]['price']) for k in ('home', 'draw', 'away')])
        elif two_way_ml and {'home', 'away'} <= set(pr):
            g[ml_key] = devig([dec(pr['home']['price']), dec(pr['away']['price'])])
    elif t == 'total' and {'over', 'under'} <= set(pr):
        pts = pr['over'].get('points')
        if pts is not None:
            tot_d[pts] = devig([dec(pr['over']['price']), dec(pr['under']['price'])])[0]
    elif t == 'spread' and {'home', 'away'} <= set(pr):
        pts = pr['home'].get('points')
        if pts is not None:
            spr_d[pts] = devig([dec(pr['home']['price']), dec(pr['away']['price'])])[0]
    elif t == 'team_total' and {'over', 'under'} <= set(pr):
        pts = pr['over'].get('points')
        side = x.get('side')
        if pts is not None and side in ('home', 'away'):
            tt_d[(side, pts)] = devig([dec(pr['over']['price']), dec(pr['under']['price'])])[0]


def load_pinnacle(sport, folder, cached=False):
    sid = PIN_SPORT_ID[sport]
    mu = get_pin(sid, 'matchups?withSpecials=false', os.path.join(folder, 'pin_mu.json'), cached=cached)
    mk = get_pin(sid, 'markets/straight?primaryOnly=false&withSpecials=false', os.path.join(folder, 'pin_mk.json'), cached=cached)

    games = {}
    if sport == 'soccer':
        for m in mu:
            if m.get('units') != 'Regular' or m.get('parentId') is not None or len(m.get('participants', [])) != 2:
                continue
            p = {x['alignment']: x['name'] for x in m['participants']}
            if 'home' not in p:
                continue
            t = datetime.datetime.fromisoformat(m['startTime'].replace('Z', '+00:00')).timestamp()
            games[m['id']] = dict(
                h=p['home'], a=p['away'], t=t, league=m['league']['name'],
                ml=None, tot={}, spr={}, tt={},
                fh_ml=None, fh_tot={}, fh_spr={}, fh_tt={},
                cor_ml=None, cor_tot={}, cor_spr={}, cor_tt={},
                cor1_ml=None, cor1_tot={}, cor1_spr={},
                bkg_ml=None, bkg_tot={}, bkg_spr={}, bkg_tt={},
            )
        child_map = {}
        for m in mu:
            u, pid = m.get('units'), m.get('parentId')
            if u in ('Corners', 'Bookings') and pid in games:
                child_map[m['id']] = (pid, u)
        for x in mk:
            if x.get('status') != 'open':
                continue
            mid, per = x['matchupId'], x.get('period')
            pr = {q['designation']: q for q in x.get('prices', [])}
            if mid in games:
                g = games[mid]
                if per == 0:
                    store_market(x, pr, 'ml', g['tot'], g['spr'], g['tt'], g, two_way_ml=False)
                elif per == 1:
                    store_market(x, pr, 'fh_ml', g['fh_tot'], g['fh_spr'], g['fh_tt'], g, two_way_ml=False)
            elif mid in child_map:
                pid, u = child_map[mid]
                g = games[pid]
                if u == 'Corners' and per == 0:
                    store_market(x, pr, 'cor_ml', g['cor_tot'], g['cor_spr'], g['cor_tt'], g, two_way_ml=False)
                elif u == 'Corners' and per == 1:
                    store_market(x, pr, 'cor1_ml', g['cor1_tot'], g['cor1_spr'], {}, g, two_way_ml=False)
                elif u == 'Bookings' and per == 0:
                    store_market(x, pr, 'bkg_ml', g['bkg_tot'], g['bkg_spr'], g['bkg_tt'], g, two_way_ml=False)
        return {k: v for k, v in games.items() if v['ml']}

    if sport == 'basketball':
        for m in mu:
            if m.get('units') != 'Regular' or m.get('parentId') is not None or len(m.get('participants', [])) != 2:
                continue
            p = {x['alignment']: x['name'] for x in m['participants']}
            if 'home' not in p:
                continue
            t = datetime.datetime.fromisoformat(m['startTime'].replace('Z', '+00:00')).timestamp()
            games[m['id']] = dict(
                h=p['home'], a=p['away'], t=t, league=m['league']['name'],
                ml=None, tot={}, spr={}, tt={},
                fh_ml=None, fh_tot={}, fh_spr={}, fh_tt={},
            )
        for x in mk:
            if x.get('status') != 'open':
                continue
            mid, per = x['matchupId'], x.get('period')
            if mid not in games:
                continue
            pr = {q['designation']: q for q in x.get('prices', [])}
            g = games[mid]
            if per == 0:
                store_market(x, pr, 'ml', g['tot'], g['spr'], g['tt'], g, two_way_ml=True)
            elif per == 1:
                store_market(x, pr, 'fh_ml', g['fh_tot'], g['fh_spr'], g['fh_tt'], g, two_way_ml=True)
        return {k: v for k, v in games.items() if v['ml'] or v['spr'] or v['tot']}

    if sport == 'tennis':
        for m in mu:
            if m.get('units') != 'Sets' or m.get('parentId') is not None or len(m.get('participants', [])) != 2:
                continue
            p = {x['alignment']: x['name'] for x in m['participants']}
            if 'home' not in p:
                continue
            t = datetime.datetime.fromisoformat(m['startTime'].replace('Z', '+00:00')).timestamp()
            games[m['id']] = dict(
                h=p['home'], a=p['away'], t=t, league=m['league']['name'],
                ml=None, sets_spr={}, sets_tot={},
                s1_ml=None,
                gm_spr={}, gm_tot={}, gm_tt={},
                gm1_spr={}, gm1_tot={},
            )
        child_map = {}
        for m in mu:
            u, pid = m.get('units'), m.get('parentId')
            if u == 'Games' and pid in games:
                child_map[m['id']] = pid
        for x in mk:
            if x.get('status') != 'open':
                continue
            mid, per = x['matchupId'], x.get('period')
            pr = {q['designation']: q for q in x.get('prices', [])}
            if mid in games:
                g = games[mid]
                if per == 0:
                    store_market(x, pr, 'ml', g['sets_tot'], g['sets_spr'], {}, g, two_way_ml=True)
                elif per == 1:
                    store_market(x, pr, 's1_ml', {}, {}, {}, g, two_way_ml=True)
            elif mid in child_map:
                g = games[child_map[mid]]
                if per == 0:
                    store_market(x, pr, 'ml', g['gm_tot'], g['gm_spr'], g['gm_tt'], g, two_way_ml=True)
                elif per == 1:
                    store_market(x, pr, 's1_ml', g['gm1_tot'], g['gm1_spr'], {}, g, two_way_ml=True)
        return {k: v for k, v in games.items() if v['ml'] or v['gm_spr'] or v['gm_tot']}

    raise ValueError(f"Unsupported sport: {sport}")


def match_games(sport, sb_games, pin):
    """Return {eid: (pin_id, swapped)}."""
    out = {}
    if sport == 'tennis':
        max_dt = 6 * 3600  # tennis matches often slip due to court delays
        min_sim = 0.72
        for eid, (h, a, t, _tour) in sb_games.items():
            best = None
            for pid, g in pin.items():
                if abs(g['t'] - t) > max_dt:
                    continue
                s_norm = (sim_person(h, g['h']) + sim_person(a, g['a'])) / 2
                s_swap = (sim_person(h, g['a']) + sim_person(a, g['h'])) / 2
                if s_swap > s_norm:
                    cand = (s_swap, pid, True, min(sim_person(h, g['a']), sim_person(a, g['h'])))
                else:
                    cand = (s_norm, pid, False, min(sim_person(h, g['h']), sim_person(a, g['a'])))
                if best is None or cand[0] > best[0]:
                    best = cand
            if best and best[0] >= min_sim and best[3] >= 0.65:
                out[eid] = (best[1], best[2])
        return out

    max_dt = 1800 if sport == 'basketball' else 900
    min_sim = 0.65 if sport == 'basketball' else 0.62
    for eid, (h, a, t, tour) in sb_games.items():
        sb_w = ('women' in tour.lower() or 'femenina' in tour.lower() or h.endswith(' W'))
        best = None
        for pid, g in pin.items():
            if abs(g['t'] - t) > max_dt:
                continue
            pin_w = ('women' in g['league'].lower() or 'femenina' in g['league'].lower() or g['h'].endswith(' W'))
            if sb_w != pin_w:
                continue
            sh = sim_team(h, g['h'])
            sa = sim_team(a, g['a'])
            if min(sh, sa) < 0.45:
                continue
            s = (sh + sa) / 2
            if best is None or s > best[0]:
                best = (s, pid)
        if best and best[0] >= min_sim:
            out[eid] = (best[1], False)
    return out


def price_soccer(r, g, model):
    mid, d, s = r['mid'], r['desc'], r['spec']
    sd = parse_spec(s)
    pH, pD, pA = g['ml']
    G = model
    n = len(G)
    cells = [(i, j, G[i][j]) for i in range(n) for j in range(n)]

    def P(f):
        return sum(p for i, j, p in cells if f(i, j))

    tot_v = spec_float(sd, 'total')
    hcp_v = spec_float(sd, 'hcp')

    # --- FULL-TIME REGULAR ---
    if mid == '1':
        return ({'Home': pH, 'Draw': pD, 'Away': pA}[d], 0, 'direct', 'FT')
    if mid == '10':
        return ({'Home or Draw': pH + pD, 'Draw or Away': pD + pA, 'Home or Away': pH + pA}[d], 0, 'direct', 'FT')
    if mid == '11':
        return ({'Home': pH, 'Away': pA}[d], pD, 'direct', 'FT')
    if mid == '18' and tot_v is not None and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        if is_half_line(tot_v) and tot_v in g['tot']:
            return (g['tot'][tot_v] if over else 1 - g['tot'][tot_v], 0, 'direct', 'FT')
        if tot_v % 1 == 0:
            push = P(lambda i, j: i + j == tot_v)
            if tot_v in g['tot']:
                q = g['tot'][tot_v] if over else 1 - g['tot'][tot_v]
                return (q * (1 - push), push, 'direct', 'FT')
            return (P(lambda i, j: (i + j > tot_v) if over else (i + j < tot_v)), push, 'model', 'FT')
        return (P(lambda i, j: (i + j > tot_v) if over else (i + j < tot_v)), 0, 'model', 'FT')
    if mid in ('19', '20') and tot_v is not None and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '19' else 'away'
        over = d.startswith('Over')
        if is_half_line(tot_v) and (side, tot_v) in g['tt']:
            q = g['tt'][(side, tot_v)]
            return (q if over else 1 - q, 0, 'direct', 'FT')
        goals = (lambda i, j: i) if side == 'home' else (lambda i, j: j)
        push = P(lambda i, j: goals(i, j) == tot_v)
        if tot_v % 1 == 0 and (side, tot_v) in g['tt']:
            q = g['tt'][(side, tot_v)] if over else 1 - g['tt'][(side, tot_v)]
            return (q * (1 - push), push, 'direct', 'FT')
        return (P(lambda i, j: (goals(i, j) > tot_v) if over else (goals(i, j) < tot_v)), push, 'model', 'FT')
    if mid == '16' and hcp_v is not None:
        home = d.startswith('Home')
        if is_half_line(hcp_v) and hcp_v in g['spr']:
            q = g['spr'][hcp_v]
            return (q if home else 1 - q, 0, 'direct', 'FT')
        if abs(hcp_v * 2 % 1) > 1e-9:
            return None
        push = P(lambda i, j: i + hcp_v == j)
        if hcp_v % 1 == 0 and hcp_v in g['spr']:
            q = g['spr'][hcp_v] if home else 1 - g['spr'][hcp_v]
            return (q * (1 - push), push, 'direct', 'FT')
        win = P(lambda i, j: (i + hcp_v > j) if home else (j - hcp_v > i))
        return (win, push, 'model', 'FT')
    if mid == '14' and ':' in s:
        a, b = map(int, sd['hcp'].split(':'))
        if d.startswith('Home'):
            return (P(lambda i, j: i + a > j + b), 0, 'model', 'FT')
        if d.startswith('Away'):
            return (P(lambda i, j: j + b > i + a), 0, 'model', 'FT')
        return (P(lambda i, j: i + a == j + b), 0, 'model', 'FT')
    if mid == '29':
        gg = P(lambda i, j: i > 0 and j > 0)
        return (gg if d == 'Yes' else 1 - gg, 0, 'model', 'FT')
    if mid in ('854', '858', '860', '862') and d.startswith(('Yes', 'No')):
        md = r['mdesc']
        side_win = (lambda i, j: i > j) if md.startswith('Home') else (lambda i, j: j > i)
        if 'Over 2.5' in md:
            other = lambda i, j: i + j > 2.5
        elif 'GG' in md:
            other = lambda i, j: i > 0 and j > 0
        else:
            return None
        y = P(lambda i, j: side_win(i, j) or other(i, j))
        return (y if d.startswith('Yes') else 1 - y, 0, 'model', 'FT')

    # --- 1ST HALF REGULAR ---
    if mid == '60' and g['fh_ml']:
        fH, fD, fA = g['fh_ml']
        return ({'Home': fH, 'Draw': fD, 'Away': fA}[d], 0, 'direct', '1H')
    if mid == '63' and g['fh_ml']:
        fH, fD, fA = g['fh_ml']
        return ({'Home or Draw': fH + fD, 'Draw or Away': fD + fA, 'Home or Away': fH + fA}[d], 0, 'direct', '1H')
    if mid == '64' and g['fh_ml']:
        fH, fD, fA = g['fh_ml']
        return ({'Home': fH, 'Away': fA}[d], fD, 'direct', '1H')
    if mid == '68' and is_half_line(tot_v) and tot_v in g['fh_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['fh_tot'][tot_v] if over else 1 - g['fh_tot'][tot_v], 0, 'direct', '1H')
    if mid in ('69', '70') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '69' else 'away'
        if (side, tot_v) in g['fh_tt']:
            q = g['fh_tt'][(side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', '1H')
    if mid == '66' and is_half_line(hcp_v) and hcp_v in g['fh_spr']:
        home = d.startswith('Home')
        q = g['fh_spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', '1H')

    # --- CORNERS ---
    if mid == '162' and g['cor_ml']:
        cH, cD, cA = g['cor_ml']
        return ({'Home': cH, 'Draw': cD, 'Away': cA}[d], 0, 'direct', 'CORNERS')
    if mid == '166' and is_half_line(tot_v) and tot_v in g['cor_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['cor_tot'][tot_v] if over else 1 - g['cor_tot'][tot_v], 0, 'direct', 'CORNERS')
    if mid == '165' and is_half_line(hcp_v) and hcp_v in g['cor_spr']:
        home = d.startswith('Home')
        q = g['cor_spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', 'CORNERS')
    if mid in ('900300', '900301') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '900300' else 'away'
        if (side, tot_v) in g['cor_tt']:
            q = g['cor_tt'][(side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', 'CORNERS')
    if mid == '177' and is_half_line(tot_v) and tot_v in g['cor1_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['cor1_tot'][tot_v] if over else 1 - g['cor1_tot'][tot_v], 0, 'direct', '1H-COR')
    if mid == '176' and is_half_line(hcp_v) and hcp_v in g['cor1_spr']:
        home = d.startswith('Home')
        q = g['cor1_spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', '1H-COR')

    # --- BOOKINGS ---
    if mid == '136' and g['bkg_ml']:
        bH, bD, bA = g['bkg_ml']
        return ({'Home': bH, 'Draw': bD, 'Away': bA}[d], 0, 'direct', 'BOOKINGS')
    if mid == '139' and is_half_line(tot_v) and tot_v in g['bkg_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['bkg_tot'][tot_v] if over else 1 - g['bkg_tot'][tot_v], 0, 'direct', 'BOOKINGS')
    if mid == '900312' and is_half_line(hcp_v) and hcp_v in g['bkg_spr']:
        home = d.startswith('Home')
        q = g['bkg_spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', 'BOOKINGS')
    if mid in ('900304', '900305') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '900304' else 'away'
        if (side, tot_v) in g['bkg_tt']:
            q = g['bkg_tt'][(side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', 'BOOKINGS')

    return None


def price_basketball(r, g):
    """Direct Pinnacle pricing for Basketball (FT incl. OT + 1st Half, .5 lines + ML)."""
    mid, d, s = r['mid'], r['desc'], r['spec']
    sd = parse_spec(s)
    tot_v = spec_float(sd, 'total')
    hcp_v = spec_float(sd, 'hcp')

    # Full-time incl. Overtime (matches Pinnacle period=0)
    if mid == '219' and g['ml'] and d in ('Home', 'Away'):
        return (g['ml'][0] if d == 'Home' else g['ml'][1], 0, 'direct', 'FT-OT')
    if mid == '223' and is_half_line(hcp_v) and hcp_v in g['spr']:
        home = d.startswith('Home')
        q = g['spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', 'FT-OT')
    if mid == '225' and is_half_line(tot_v) and tot_v in g['tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['tot'][tot_v] if over else 1 - g['tot'][tot_v], 0, 'direct', 'FT-OT')
    if mid in ('227', '228') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '227' else 'away'
        if (side, tot_v) in g['tt']:
            q = g['tt'][(side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', 'FT-OT')

    # 1st Half (matches Pinnacle period=1)
    if mid == '64' and g['fh_ml'] and d in ('Home', 'Away'):
        # 2-way DNB (pushes on HT tie; conservative ~2.5% HT tie push rate)
        q_push = 0.025
        p_cond = g['fh_ml'][0] if d == 'Home' else g['fh_ml'][1]
        return (p_cond * (1 - q_push), q_push, 'direct', '1H')
    if mid == '66' and is_half_line(hcp_v) and hcp_v in g['fh_spr']:
        home = d.startswith('Home')
        q = g['fh_spr'][hcp_v]
        return (q if home else 1 - q, 0, 'direct', '1H')
    if mid == '68' and is_half_line(tot_v) and tot_v in g['fh_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['fh_tot'][tot_v] if over else 1 - g['fh_tot'][tot_v], 0, 'direct', '1H')
    if mid in ('69', '70') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        side = 'home' if mid == '69' else 'away'
        if (side, tot_v) in g['fh_tt']:
            q = g['fh_tt'][(side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', '1H')

    return None


def price_tennis(r, g, swapped=False):
    """Direct Pinnacle pricing for Tennis (swap-aware for Home/Away reversal)."""
    mid, d, s = r['mid'], r['desc'], r['spec']
    sd = parse_spec(s)
    tot_v = spec_float(sd, 'total')
    hcp_v = spec_float(sd, 'hcp')
    setnr = sd.get('setnr')

    def spread_prob(spr_dict, sb_home, sv):
        pin_pts = -sv if swapped else sv
        if pin_pts not in spr_dict:
            return None
        q = spr_dict[pin_pts]
        is_pin_home = (not sb_home) if swapped else sb_home
        return q if is_pin_home else 1 - q

    # Match Winner (Sets period=0 ML)
    if mid == '186' and g['ml'] and d in ('Home', 'Away'):
        is_pin_home = (d == 'Away') if swapped else (d == 'Home')
        return (g['ml'][0] if is_pin_home else g['ml'][1], 0, 'direct', 'MATCH')

    # Set Handicap (.5 lines)
    if mid == '188' and is_half_line(hcp_v):
        sb_home = d.startswith('Home')
        p = spread_prob(g['sets_spr'], sb_home, hcp_v)
        if p is not None:
            return (p, 0, 'direct', 'SETS')

    # To win a set (Best of 3 confirmed via 2.5 total sets line)
    if mid in ('192', '193') and d in ('Yes', 'No') and 2.5 in g['sets_tot']:
        sb_home = (mid == '192')
        # SB side winning a set == SB side (+1.5) sets
        # On Pinnacle, if sb_home=True: Home (+1.5) -> hcp=+1.5; if sb_home=False: Away (+1.5) -> hcp=-1.5
        sv = 1.5 if sb_home else -1.5
        p_yes = spread_prob(g['sets_spr'], sb_home, sv)
        if p_yes is not None:
            return (p_yes if d == 'Yes' else 1 - p_yes, 0, 'direct', 'SETS')

    # 1st Set Winner
    if mid == '202' and setnr == '1' and g['s1_ml'] and d in ('Home', 'Away'):
        is_pin_home = (d == 'Away') if swapped else (d == 'Home')
        return (g['s1_ml'][0] if is_pin_home else g['s1_ml'][1], 0, 'direct', '1ST-SET')

    # Match Game Handicap (.5 lines)
    if mid == '187' and is_half_line(hcp_v):
        sb_home = d.startswith('Home')
        p = spread_prob(g['gm_spr'], sb_home, hcp_v)
        if p is not None:
            return (p, 0, 'direct', 'GAMES')

    # Match Total Games (.5 lines)
    if mid == '189' and is_half_line(tot_v) and tot_v in g['gm_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['gm_tot'][tot_v] if over else 1 - g['gm_tot'][tot_v], 0, 'direct', 'GAMES')

    # Player Total Games (.5 lines)
    if mid in ('190', '191') and is_half_line(tot_v) and d.split()[0] in ('Over', 'Under'):
        sb_side = 'home' if mid == '190' else 'away'
        pin_side = ('away' if sb_side == 'home' else 'home') if swapped else sb_side
        if (pin_side, tot_v) in g['gm_tt']:
            q = g['gm_tt'][(pin_side, tot_v)]
            return (q if d.startswith('Over') else 1 - q, 0, 'direct', 'GAMES')

    # 1st Set Game Handicap (.5 lines)
    if mid == '203' and setnr == '1' and is_half_line(hcp_v):
        sb_home = d.startswith('Home')
        p = spread_prob(g['gm1_spr'], sb_home, hcp_v)
        if p is not None:
            return (p, 0, 'direct', '1S-GM')

    # 1st Set Total Games (.5 lines)
    if mid == '204' and setnr == '1' and is_half_line(tot_v) and tot_v in g['gm1_tot'] and d.split()[0] in ('Over', 'Under'):
        over = d.startswith('Over')
        return (g['gm1_tot'][tot_v] if over else 1 - g['gm1_tot'][tot_v], 0, 'direct', '1S-GM')

    return None


def classify_bucket(r, sport):
    text = f"{r.get('tour', '')} {r.get('cat', '')} {r.get('h', '')} {r.get('a', '')}".lower()
    if any(tok in text for tok in CUP_OR_MINOR_TOKENS) or r.get('h', '').endswith(' W'):
        return 'cup_minor'
    if sport == 'tennis' and 'itf' in text:
        return 'cup_minor'
    return 'main'


def is_under_or_no(r):
    d = r['desc']
    return d.startswith('Under') or 'Under' in d or (r['mid'] in ('29', '192', '193') and d == 'No')


def fmt_row(x):
    edge = (x['ev'] - 1) * 100
    fodds = f"{x['fair_odds']:.2f}" if x.get('fair_odds') else '-'
    sw = ' [SWAP]' if x.get('swapped') else ''
    return (
        f"+{edge:5.2f}% [{x['cat']:8} {x['src']:6}] | {x['tour'][:24]:24} | "
        f"{x['h']} v {x['a']}{sw} | {x['mdesc']} {x['desc']} {x['spec']} "
        f"@ {x['odds']} (Pin fair {fodds}, p={x['fair']:.3f}, SB={x['p']:.3f})"
    )


def detect_sport(R, override=None):
    if override:
        s = override.lower()
        return 'soccer' if s in ('soccer', 'football') else ('basketball' if s in ('basketball', 'nba') else s)
    for r in R[:20]:
        if r.get('sport') in PIN_SPORT_ID:
            return r['sport']
        sid = r.get('sid')
        if sid == 'sr:sport:2':
            return 'basketball'
        if sid == 'sr:sport:5':
            return 'tennis'
    return 'soccer'


def main():
    args = sys.argv[1:]
    flags = set()
    sport_override = None
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--sport' and i + 1 < len(args):
            sport_override = args[i + 1]
            i += 2
        elif a.startswith('--sport='):
            sport_override = a.split('=', 1)[1]
            i += 1
        elif a.startswith('--'):
            flags.add(a)
            i += 1
        else:
            pos.append(a)
            i += 1

    rows_path = pos[0]
    min_ev = float(pos[1]) if len(pos) > 1 else 1.00
    cached = '--cached' in flags
    no_unders = '--no-unders' in flags
    show_all = '--all' in flags

    folder = os.path.dirname(os.path.abspath(rows_path))
    R = json.load(open(rows_path, encoding='utf-8'))
    sport = detect_sport(R, sport_override)
    pin = load_pinnacle(sport, folder, cached=cached)

    sbg = {}
    for r in R:
        sbg.setdefault(r['eid'], (r['h'], r['a'], r['t'] if r['t'] < 1e11 else r['t'] / 1000, r.get('tour', '')))
    mp = match_games(sport, sbg, pin)

    models = {}
    res = []
    for r in R:
        m_info = mp.get(r['eid'])
        if m_info is None:
            continue
        pid, swapped = m_info
        g = pin[pid]
        try:
            if sport == 'soccer':
                if pid not in models:
                    lines = [k for k in g['tot'] if is_half_line(k)]
                    line = min(lines, key=lambda k: abs(k - 2.5)) if lines else None
                    lh, la = fit(g['ml'][0], g['ml'][2], line, g['tot'][line] if line is not None else None)
                    models[pid] = grid(lh, la)
                pr = price_soccer(r, g, models[pid])
            elif sport == 'basketball':
                pr = price_basketball(r, g)
            elif sport == 'tennis':
                pr = price_tennis(r, g, swapped=swapped)
            else:
                pr = None
        except (KeyError, ValueError):
            pr = None
        if not pr:
            continue
        p, push, src, cat = pr
        ev = r['odds'] * p + push
        fair_odds = round((1 - push) / p, 3) if p > 0 else None
        res.append(dict(
            r, sport=sport, fair=round(p, 4), push=round(push, 4), ev=round(ev, 4),
            fair_odds=fair_odds, src=src, cat=cat, swapped=swapped,
            bucket=classify_bucket(r, sport), pin=f"{g['h']} v {g['a']}"
        ))

    res.sort(key=lambda x: -x['ev'])
    json.dump(res, open(os.path.join(folder, 'pinx_out.json'), 'w', encoding='utf-8'))

    cats = {}
    for x in res:
        cats[x['cat']] = cats.get(x['cat'], 0) + 1
    cat_summary = ', '.join(f"{k}:{v}" for k, v in sorted(cats.items()))
    bf = SB_BONUS_FACTOR[sport]
    print(
        f"[{sport.upper()} | SB bonus factor {bf:.2f}x] "
        f"SportyBet games {len(sbg)}, Pinnacle games {len(pin)}, "
        f"matched {len(mp)}/{len(sbg)}, priced {len(res)} ({cat_summary})"
    )

    hits = [x for x in res if x['ev'] >= min_ev and (not no_unders or not is_under_or_no(x))]
    direct_main = [x for x in hits if x['src'] == 'direct' and x['bucket'] == 'main']
    direct_cup = [x for x in hits if x['src'] == 'direct' and x['bucket'] == 'cup_minor']
    model_hits = [x for x in hits if x['src'] == 'model']

    print(f"\n=== MAIN / SENIOR LEAGUES — DIRECT PINNACLE +EV (EV >= {min_ev:.2f}) [{len(direct_main)}] ===")
    for x in direct_main:
        print(' ', fmt_row(x))

    print(f"\n=== CUP / YOUTH / MINOR / ITF — DIRECT PINNACLE +EV (EV >= {min_ev:.2f}) [{len(direct_cup)}] ===")
    for x in direct_cup:
        print(' ', fmt_row(x))

    if show_all and model_hits:
        print(f"\n=== POISSON MODEL-PRICED +EV (LESS RELIABLE) [{len(model_hits)}] ===")
        for x in model_hits:
            print(' ', fmt_row(x))
    elif model_hits:
        print(f"\n({len(model_hits)} Poisson model-only selections >= {min_ev:.2f} saved in pinx_out.json; pass --all to display)")


if __name__ == '__main__':
    main()
