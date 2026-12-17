"""Ticket tracker: follows a booking code and sends Telegram alerts until every leg is settled.

Alerts:
  - a goal in any game on the ticket (with minute and score)
  - a leg's market closing or getting suspended for good (for "Goal Scored by a Substitution: No",
    this is how a sub goal shows up before the leg is graded)
  - a leg graded WON or LOST
  - a game reaching full time
  - a final summary when the whole ticket is settled: won/lost legs and the ticket result

  python track.py --code RCZTN8 [--stake 200] [--hours 5.5] [--every 30] [--telegram]
"""
import html, re, sys, time
from livebook import Conn, tg_send, arg

CODE = arg('--code', 'RCZTN8').upper()
STAKE = float(arg('--stake', '0'))
EVERY = float(arg('--every', '30'))
HOURS = float(arg('--hours', '5.5'))
TG = '--telegram' in sys.argv
C = Conn()
q = html.escape
MST = {0: 'open', 1: 'suspended', 2: 'closed', 3: 'settled'}


def say(text):
    print(re.sub('<[^>]+>', '', text), flush=True)
    if TG:
        tg_send(text)
        time.sleep(1.2)


def legs():
    d = C.req('GET', f'/api/ng/orders/share/{CODE}')['data']
    out = {}
    for ev in d['outcomes']:
        for m in ev['markets']:
            for o in m['outcomes']:
                out[ev['eventId']] = dict(
                    g=f"{ev['homeTeamName']} v {ev['awayTeamName']}", score=ev.get('setScore') or '',
                    ms=ev.get('matchStatus') or '', clock=ev.get('playedSeconds') or '',
                    mk=m.get('desc') or '', pick=o.get('desc') or '', odds=float(o.get('odds') or 1),
                    mstat=m.get('status'), win=o.get('isWinning'), t=ev.get('estimateStartTime', 0))
    return out


def ended(L):
    return L['ms'].lower() in ('ended', 'ft', 'aet', 'ap', 'full time') or L['win'] is not None


def line(L):
    return f"<b>{q(L['g'])}</b> {q(L['score'])}"


def goals(sc):
    try:
        a, b = sc.split(':')
        return int(a) + int(b)
    except Exception:
        return None


def mins(L):
    return (L['clock'].split(':')[0] + "'") if L['clock'] else ''


def main():
    prev = None
    stop = time.time() + HOURS * 3600
    fails = 0
    while time.time() < stop:
        try:
            cur = legs()
            fails = 0
        except Exception as ex:
            fails += 1
            print('read failed', type(ex).__name__, flush=True)
            if fails == 10:
                say(f'⚠️ Tracker for <code>{CODE}</code> cannot read the code (10 tries in a row). Still trying.')
            time.sleep(EVERY)
            continue
        if prev is None:
            tot = 1.0
            for L in cur.values():
                tot *= L['odds']
            say(f"👀 Tracking <code>{CODE}</code>: {len(cur)} legs @{tot:.2f}. "
                "I'll ping on every goal, any sub-goal sign, each leg graded, each full time, and the final result.")
        else:
            for eid, L in cur.items():
                P = prev.get(eid)
                if not P:
                    continue
                gl, gp = goals(L['score']), goals(P['score'])
                if gl is not None and gp is not None and gl < gp:
                    say(f"↩️ Goal taken back (VAR or feed fix): {line(L)}")
                if gl is not None and gp is not None and gl > gp:
                    hint = ''
                    if L['mk'].startswith('Goal Scored by a Substitution'):
                        m = int(L['clock'].split(':')[0]) if L['clock'][:1].isdigit() else 0
                        hint = ('\n<i>First half, before most subs. Probably not a sub.</i>' if L['ms'] == 'H1' and m < 40
                                else '\n<i>Second half: could be a sub. Watching the leg.</i>')
                    say(f"⚽ Goal {mins(L)}: {line(L)}{hint}")
                if L['mstat'] != P['mstat'] and L['win'] is None and L['mstat'] in (2, 3):
                    say(f"🚨 {line(L)}: <b>{q(L['mk'])}</b> market {MST.get(L['mstat'], L['mstat'])} at {mins(L)}. "
                        "If a sub just scored, this leg is gone.")
                if L['win'] != P['win'] and L['win'] is not None:
                    say(f"{'✅ WON' if L['win'] == 1 else '❌ LOST'}: {line(L)}  ·  {q(L['mk'])}: {q(L['pick'])} @{L['odds']:.2f}")
                elif L['ms'] != P['ms'] and L['ms'].lower() in ('ended', 'ft', 'aet', 'ap'):
                    say(f"🏁 Full time: {line(L)}. Waiting for the leg to be graded.")
        prev = cur
        if all(L['win'] is not None for L in cur.values()):
            won = [L for L in cur.values() if L['win'] == 1]
            lost = [L for L in cur.values() if L['win'] == 0]
            tot = 1.0
            for L in cur.values():
                tot *= L['odds']
            head = (f"🏆 <b>{CODE} WON</b> @{tot:.2f}" + (f": about ₦{STAKE * tot:,.0f} before bonus" if STAKE else '')
                    if not lost else f"💔 <b>{CODE} LOST</b>: {len(won)} won, {len(lost)} lost")
            body = [head, '']
            if lost:
                body.append('<b>Lost</b>')
                body += [f"❌ {line(L)}" for L in lost]
                body.append('')
            body.append('<b>Won</b>')
            body += [f"✅ {line(L)}" for L in won]
            say('\n'.join(body))
            return
        time.sleep(EVERY)
    say(f'⏱ Tracker for <code>{CODE}</code> ran out of time before every leg was graded.')


if __name__ == '__main__':
    main()
