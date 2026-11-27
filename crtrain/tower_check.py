# tower_check.py -- warum zeigt der Bot andere Kronen als check_data?
# Nutzung: python tower_check.py C:\crbot\selbst\self_XXXX.jsonl
# Spielt die Aufnahme dreimal durch (own aus der Datei / own=0 / own=1, wie replay_result in play.py),
# zeigt pro Turm Seite, Max-HP, tiefsten HP-Wert, letzten Tick mit Eintrag und die Kronen
# VOR und NACH finalize().
import sys, glob

from build_dataset import load_ticks, split_episodes, learn_norms
from tracker import GameTracker


def run(ep, norms, own):
    tr = GameTracker(norms)
    if own is not None:
        tr.own = own
    last_seen, min_hp = {}, {}
    for i, tk in enumerate(ep):
        if own is not None:
            tk = dict(tk)
            tk["own"] = own
        tr.update(tk)
        for e in tk["ents"]:
            b = e["b"]
            if b in tr.towers:
                last_seen[b] = i
                min_hp[b] = min(min_hp.get(b, e["hp"]), e["hp"])
    return tr, last_seen, min_hp


def main():
    paths = sorted({p for g in sys.argv[1:] for p in glob.glob(g)})
    if not paths:
        sys.exit("keine Datei gefunden -- vollen Pfad angeben")
    eps = split_episodes(load_ticks(paths))
    norms = learn_norms(eps)
    for k, ep in enumerate(eps):
        print(f"\n=== Episode {k}: {len(ep)} Ticks")
        for own in (None, 0, 1):
            tr, last_seen, min_hp = run(ep, norms, own)
            pre = (tr.crowns(0), tr.crowns(1))
            pk = getattr(tr, "pending_kill", None)
            tr.finalize()
            post = (tr.crowns(0), tr.crowns(1))
            print(f"-- own={own}: Kronen vor finalize {pre[0]}:{pre[1]}, nach finalize {post[0]}:{post[1]}, "
                  f"pending_kill={pk}, tower_side klar={bool(tr.tower_side)}")
            for b in tr.towers:
                print(f"   Turm {b}: Seite {tr.tower_side.get(b)}  mh {tr.tower_mh.get(b)}  "
                      f"hp zuletzt {tr.tower_hp.get(b)}  tiefster Wert {min_hp.get(b)}  "
                      f"zuletzt in Liste bei Tick {last_seen.get(b)} von {len(ep) - 1}")


if __name__ == "__main__":
    main()
