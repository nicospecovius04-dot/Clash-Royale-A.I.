# cards.py -- Karten-ID -> (Name, Elixir, Rolle). Quelle: RoyaleAPI/cr-api-data,
# Anker am Build verifiziert (26000003=Giant, 26000001=Archers, 28000001=Arrows).
ROLES = ["tank","dps","swarm","ranged","spell","building","wincon"]

CARDS = {
 26000000:("Knight",3,"dps"),26000001:("Archers",3,"ranged"),26000002:("Goblins",2,"swarm"),
 26000003:("Giant",5,"tank"),26000004:("P.E.K.K.A",7,"tank"),26000005:("Minions",3,"swarm"),
 26000006:("Balloon",5,"wincon"),26000007:("Witch",5,"ranged"),26000008:("Barbarians",5,"swarm"),
 26000009:("Golem",8,"tank"),26000010:("Skeletons",1,"swarm"),26000011:("Valkyrie",4,"dps"),
 26000012:("Skeleton Army",3,"swarm"),26000013:("Bomber",2,"ranged"),26000014:("Musketeer",4,"ranged"),
 26000015:("Baby Dragon",4,"ranged"),26000016:("Prince",5,"wincon"),26000017:("Wizard",5,"ranged"),
 26000018:("Mini P.E.K.K.A",4,"dps"),26000019:("Spear Goblins",2,"ranged"),26000020:("Giant Skeleton",6,"tank"),
 26000021:("Hog Rider",4,"wincon"),26000022:("Minion Horde",5,"swarm"),26000023:("Ice Wizard",3,"ranged"),
 26000024:("Royal Giant",6,"wincon"),26000025:("Guards",3,"swarm"),26000026:("Princess",3,"ranged"),
 26000027:("Dark Prince",4,"dps"),26000028:("Three Musketeers",9,"ranged"),26000029:("Lava Hound",7,"tank"),
 26000030:("Ice Spirit",1,"swarm"),26000031:("Fire Spirit",1,"swarm"),26000032:("Miner",3,"wincon"),
 26000033:("Sparky",6,"dps"),26000034:("Bowler",5,"ranged"),26000035:("Lumberjack",4,"dps"),
 26000036:("Battle Ram",4,"wincon"),26000037:("Inferno Dragon",4,"dps"),26000038:("Ice Golem",2,"tank"),
 26000039:("Mega Minion",3,"dps"),26000040:("Dart Goblin",3,"ranged"),26000041:("Goblin Gang",3,"swarm"),
 26000042:("Electro Wizard",4,"ranged"),26000043:("Elite Barbarians",6,"dps"),26000044:("Hunter",4,"ranged"),
 26000045:("Executioner",5,"ranged"),26000046:("Bandit",3,"dps"),26000047:("Royal Recruits",7,"swarm"),
 26000048:("Night Witch",4,"ranged"),26000049:("Bats",2,"swarm"),26000050:("Royal Ghost",3,"dps"),
 26000051:("Ram Rider",5,"wincon"),26000052:("Zappies",4,"ranged"),26000053:("Rascals",5,"dps"),
 26000054:("Cannon Cart",5,"dps"),26000055:("Mega Knight",7,"tank"),26000056:("Skeleton Barrel",3,"wincon"),
 26000057:("Flying Machine",4,"ranged"),26000058:("Wall Breakers",2,"wincon"),26000059:("Royal Hogs",5,"wincon"),
 26000060:("Goblin Giant",6,"tank"),26000061:("Fisherman",3,"dps"),26000062:("Magic Archer",4,"ranged"),
 26000063:("Electro Dragon",5,"ranged"),26000064:("Firecracker",3,"ranged"),26000065:("Mighty Miner",4,"dps"),
 26000067:("Elixir Golem",3,"tank"),26000068:("Battle Healer",4,"dps"),26000069:("Skeleton King",4,"tank"),
 26000072:("Archer Queen",5,"ranged"),26000074:("Golden Knight",4,"dps"),26000077:("Monk",5,"dps"),
 26000080:("Skeleton Dragons",4,"ranged"),26000084:("Electro Spirit",1,"swarm"),26000085:("Electro Giant",7,"tank"),
 26000086:("Raging Prince",5,"wincon"),26000087:("Phoenix",4,"dps"),
 27000000:("Cannon",3,"building"),27000003:("Inferno Tower",5,"building"),27000006:("Tesla",4,"building"),
 27000008:("X-Bow",6,"wincon"),27000009:("Tombstone",3,"building"),27000013:("Goblin Drill",4,"wincon"),
 28000000:("Fireball",4,"spell"),28000001:("Arrows",3,"spell"),28000002:("Rage",2,"spell"),
 28000003:("Rocket",6,"spell"),28000004:("Goblin Barrel",3,"wincon"),28000005:("Freeze",4,"spell"),
 28000006:("Mirror",1,"spell"),28000007:("Lightning",6,"spell"),28000008:("Zap",2,"spell"),
 28000009:("Poison",4,"spell"),28000010:("Graveyard",5,"wincon"),28000011:("The Log",2,"spell"),
 28000012:("Tornado",3,"spell"),28000014:("Earthquake",3,"spell"),28000015:("Barbarian Barrel",2,"spell"),
 28000016:("Heal Spirit",1,"swarm"),28000017:("Giant Snowball",2,"spell"),28000018:("Royal Delivery",3,"spell"),
 # vorher gefehlt (Gebaeude, Event-/Super-Karten, Mother Witch, Clone, Party Rocket):
 26000066:("Super Witch",6,"ranged"),26000070:("Super Lava Hound",8,"tank"),26000071:("Super Magic Archer",5,"ranged"),
 26000073:("Santa Hog Rider",5,"wincon"),26000075:("Super Ice Golem",4,"tank"),26000078:("Super Archers",3,"ranged"),
 26000081:("Terry",4,"dps"),26000082:("Super Mini P.E.K.K.A",5,"dps"),26000083:("Mother Witch",4,"ranged"),
 27000001:("Goblin Hut",5,"building"),27000002:("Mortar",4,"wincon"),27000004:("Bomb Tower",4,"building"),
 27000005:("Barbarian Hut",6,"building"),27000007:("Elixir Collector",6,"building"),27000010:("Furnace",4,"building"),
 27000012:("Goblin Cage",4,"building"),27000014:("Party Hut",5,"building"),
 28000013:("Clone",3,"spell"),28000020:("Party Rocket",5,"spell"),
}


# --- Karten, die nicht in der Tabelle stehen (neuer als die Datenquelle) ---
# crmem liefert ihre ID trotzdem aus dem Speicher; die Kosten werden aus dem
# Elixir-Abfall gelernt (build_dataset) und ueber die Modell-Meta mitgegeben.
def in_card_range(cid):
    return isinstance(cid, int) and (26000000 <= cid < 26001000 or 27000000 <= cid < 27001000
                                     or 28000000 <= cid < 28001000)

def register(cid, cost, role=None):
    """unbekannte Karte mit gelernten Kosten aufnehmen; Rolle aus dem ID-Bereich geraten"""
    cid = int(cid)
    if cid in CARDS:
        return
    if role is None:
        role = {26: "dps", 27: "building", 28: "spell"}.get(cid // 1000000, "dps")
    CARDS[cid] = (f"#{cid}", int(cost), role)

def register_all(extra):
    for cid, cost in (extra or {}).items():
        register(int(cid), cost)
