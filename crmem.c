/* crmem v7  --  externer Speicher-Scanner/Reader fuer Android (arm64)
 * Liest ueber process_vm_readv -- keine Injektion, kein ptrace-attach.
 * Start als root:  su -c "/data/local/tmp/crmem com.supercell.clashroyale"
 *
 * NEU in v46j: altes Spieler-Objekt mit Elixier 0 schon nach 5 s ersetzen (vorher 15 s).
 *
 * NEU in v46i: altes Spieler-Objekt auch erkennen, wenn sein Elixier (1..9) 10 s stillsteht.
 *
 * NEU in v46h: Position direkt: [HP-Base-0x8]+0xA0/+0xA4 = x/y (int, Spiel-Einheiten) -> "tp" + "td".
 *
 * NEU in v46g: Befehl 'posscan <base> [sek]' (Positionsfeld suchen: Fenster +-0x800 + Zeiger, Float UND int).
 *
 * NEU in v46f: Positions-Layout erst, wenn das Feld bei >= 2 Einheiten steigt UND bei >= 2 faellt
 *   (v46e lernte noch libg+0x1c05e68 +0x20, einen Zeitgeber, der ueber 1.5 hinaus zaehlt).
 *
 * NEU in v46e: Positions-Lernen strenger (Betrag >= 1.5, Schritt >= 0.01, 6 Ticks): nach dem Update
 *   wurde ein Zeitgeber (0..0.54) als Position gelernt -> x/y/Laufrichtung kaputt.
 *
 * NEU in v46d: collect schreibt je Einheit mit Position zusaetzlich "pw" = 16 Floats ab
 *   Laufkoordinate-0x20 (x-Suche offline; x neben y war nach pos_check falsch).
 *
 * NEU in v46b: Befehl 'unitpath <base> [karten-id]' (ohne ID: jede Karte) (alle Wege Einheit -> bekannte Karte, Tiefe 3).
 *   v46c: unitpath liest die Speicherkarte neu und folgt Zeigern in ALLE lesbaren Regionen
 *   (v46b nur rw-p vom Programmstart -> nach 7 Objekten Schluss, 0 Treffer).
 *
 * NEU in v46 (Spiel-Build versionName 17.456.261206, lastUpdateTime 2026-12-02 02:19:33):
 *   - OFF_CARD_ID 0x40 -> 0x44; Hand liegt jetzt direkt bei Spieler-Base(Elixir)-0x148;
 *     Spieler-Signatur = Halter-Objekt mit Klasse libg+0x1B29208, Elixir bei +0x260.
 *     Gemessen mit handscan (2 Matches) + Elixir-Suche (1 Match). Alte Werte als Rueckfall.
 *   - NICHT neu geprueft: VTABLE_OFF (nur ents/findpos), OFF_CARD_COST/OFF_CARD_NAME, PL_OFF20/PL_OFFC0.
 *
 * NEU in v45d:
 *   - Absturz-Meldung (SIGSEGV/SIGBUS/SIGABRT/SIGFPE) auf stderr, stdout zeilenweise gepuffert:
 *     plscan/players endeten ohne jede Ausgabe -> Ursache war nicht sichtbar.
 *   - plscan meldet den Beginn der Hand-Suche.
 *   - neuer Befehl 'handscan [sek]': findet Hand-Array + Karten-ID-Feld ohne bekannte Offsets.
 *     v45e: ohne 2048er-Obergrenze, zusaetzlich direkte ID-Reihen, Beobachtung per Rohdaten-Vergleich.
 *   - Spiel-Update auf versionName 17.456.261206 (lastUpdateTime 2026-12-02 02:19:33):
 *     ALLE Offsets unten sind fuer den Build davor verifiziert und muessen neu geprueft werden.
 *
 * NEU in v45:
 *   - is_ptr per Binaersuche statt linear ueber alle Regionen (maps ist sortiert).
 *     find_player rief is_ptr fuer JEDES Wort <= 10 (fast alles Nullen) -> im Menue
 *     ohne Spieler-Signatur lief der Start-Scan minutenlang, collect gab nie eine Zeile aus.
 *   - find_player-Rueckfall bleibt auch in collect an (v45 hatte ihn dort abgeschaltet ->
 *     im Match wurde kein Spieler mehr gefunden: die feste Signatur PL_OFF20/PL_OFFC0
 *     traf am 2026-12-02 im Trainingslager nicht, nur der Weg ueber die lesbare Hand).
 *   - collect: Spieler-Suche meldet Beginn und Dauer auf stderr.
 *   - collect: Speicher-Regionen alle 5 s (ohne Einheiten jede Sekunde) neu einlesen
 *     (Meldung erst ab 20 Regionen Unterschied).
 *
 * NEU in v7:
 *   - 'd basis+offset'  rechnet den Offset jetzt wirklich (robust, mit/ohne Leerzeichen)
 *   - 's <text>'        ASCII-String-Suche ueber alle Regionen
 *   - 'hand <base>'     liest Elixir + 4 Handkarten (Name/ID/Kosten) auf einen Befehl
 *
 * ---- Verifizierte Offsets (CR-Build dieser Session) -------------------
 *   Beleg: Handkarte "Arrows" -> name "Arrows", id 28000001, cost 3.
 *   Das sind TOOL-Konstanten (kein Laufzeit-Adresskram). Bei CR-Update
 *   neu verifizieren -- aendern sich mit dem Build.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <ctype.h>
#include <math.h>
#include <unistd.h>
#include <fcntl.h>
#include <dirent.h>
#include <signal.h>
#include <errno.h>
#include <sys/uio.h>
#include <time.h>

#define OFF_ELIXIR      0x000   /* Player + : int Elixir                 */
#define OFF_HAND_ARR    0x028   /* Player + : ptr -> Karten-Array (begin)*/
#define CARD_STRIDE     0x20    /* Record-Groesse im Hand-Array          */
#define OFF_REC_STATIC  0x00    /* Record + : ptr -> Karten-Statik       */
#define OFF_CARD_COST   0x024   /* Statik + : int Elixir-Kosten          */
#define OFF_CARD_NAME   0x030   /* Statik + : inline ASCII Name          */
#define OFF_CARD_ID     0x044   /* Statik + : int Karten-ID. v46: 0x044 ab versionName 17.456.261206
                                   (handscan 2x gemessen, 2026-12-02); vorher 0x040 */

/* ---- Entity-Header-Offsets (verifiziert) ---- */
#define OFF_HP     0x000        /* int HP                              */
#define OFF_C100   0x00C        /* konstante 100 -- Teil der Signatur  */
#define OFF_MAXHP  0x010        /* int maxHP (dupliziert bei +0x14)    */
#define OFF_POS    0x100        /* float x bei +0x100, y bei +0x104    */
#define VTABLE_OFF 0x1A6C290UL   /* Positions-Klassen-Ptr relativ zur libg-Base
                                    (0x7b6990f290 - 0x7b67ea3000 = 0x1A6C290); bei CR-Update neu bestimmen */

/* ---- Karten-Tabelle (Quelle: RoyaleAPI/cr-api-data) ------------------
   Anker gegengecheckt am Build: 26000003=Giant, 26000001=Archers.
   id = feste Supercell-Karten-ID. HINWEIS: ganz neue Karten (2025/26)
   fehlen evtl. -- dann einfach eine Zeile ergaenzen. Namen aus dem
   Speicher sind unzuverlaessig, die id NICHT -> wir mappen ueber die id. */
typedef struct { uint32_t id; const char *name; int cost; const char *rarity; } CardInfo;
static const CardInfo CARDS[] = {
 {26000000,"Knight",3,"Common"},{26000001,"Archers",3,"Common"},{26000002,"Goblins",2,"Common"},
 {26000003,"Giant",5,"Rare"},{26000004,"P.E.K.K.A",7,"Epic"},{26000005,"Minions",3,"Common"},
 {26000006,"Balloon",5,"Epic"},{26000007,"Witch",5,"Epic"},{26000008,"Barbarians",5,"Common"},
 {26000009,"Golem",8,"Epic"},{26000010,"Skeletons",1,"Common"},{26000011,"Valkyrie",4,"Rare"},
 {26000012,"Skeleton Army",3,"Epic"},{26000013,"Bomber",2,"Common"},{26000014,"Musketeer",4,"Rare"},
 {26000015,"Baby Dragon",4,"Epic"},{26000016,"Prince",5,"Epic"},{26000017,"Wizard",5,"Rare"},
 {26000018,"Mini P.E.K.K.A",4,"Rare"},{26000019,"Spear Goblins",2,"Common"},{26000020,"Giant Skeleton",6,"Epic"},
 {26000021,"Hog Rider",4,"Rare"},{26000022,"Minion Horde",5,"Common"},{26000023,"Ice Wizard",3,"Legendary"},
 {26000024,"Royal Giant",6,"Common"},{26000025,"Guards",3,"Epic"},{26000026,"Princess",3,"Legendary"},
 {26000027,"Dark Prince",4,"Epic"},{26000028,"Three Musketeers",9,"Rare"},{26000029,"Lava Hound",7,"Legendary"},
 {26000030,"Ice Spirit",1,"Common"},{26000031,"Fire Spirit",1,"Common"},{26000032,"Miner",3,"Legendary"},
 {26000033,"Sparky",6,"Legendary"},{26000034,"Bowler",5,"Epic"},{26000035,"Lumberjack",4,"Legendary"},
 {26000036,"Battle Ram",4,"Rare"},{26000037,"Inferno Dragon",4,"Legendary"},{26000038,"Ice Golem",2,"Rare"},
 {26000039,"Mega Minion",3,"Rare"},{26000040,"Dart Goblin",3,"Rare"},{26000041,"Goblin Gang",3,"Common"},
 {26000042,"Electro Wizard",4,"Legendary"},{26000043,"Elite Barbarians",6,"Common"},{26000044,"Hunter",4,"Epic"},
 {26000045,"Executioner",5,"Epic"},{26000046,"Bandit",3,"Legendary"},{26000047,"Royal Recruits",7,"Common"},
 {26000048,"Night Witch",4,"Legendary"},{26000049,"Bats",2,"Common"},{26000050,"Royal Ghost",3,"Legendary"},
 {26000051,"Ram Rider",5,"Legendary"},{26000052,"Zappies",4,"Rare"},{26000053,"Rascals",5,"Common"},
 {26000054,"Cannon Cart",5,"Epic"},{26000055,"Mega Knight",7,"Legendary"},{26000056,"Skeleton Barrel",3,"Common"},
 {26000057,"Flying Machine",4,"Rare"},{26000058,"Wall Breakers",2,"Epic"},{26000059,"Royal Hogs",5,"Rare"},
 {26000060,"Goblin Giant",6,"Epic"},{26000061,"Fisherman",3,"Legendary"},{26000062,"Magic Archer",4,"Legendary"},
 {26000063,"Electro Dragon",5,"Epic"},{26000064,"Firecracker",3,"Common"},{26000065,"Mighty Miner",4,"Champion"},
 {26000066,"Super Witch",6,"Legendary"},{26000067,"Elixir Golem",3,"Rare"},{26000068,"Battle Healer",4,"Rare"},
 {26000069,"Skeleton King",4,"Champion"},{26000070,"Super Lava Hound",8,"Legendary"},{26000071,"Super Magic Archer",5,"Legendary"},
 {26000072,"Archer Queen",5,"Champion"},{26000073,"Santa Hog Rider",5,"Legendary"},{26000074,"Golden Knight",4,"Champion"},
 {26000075,"Super Ice Golem",4,"Legendary"},{26000077,"Monk",5,"Champion"},{26000078,"Super Archers",3,"Legendary"},
 {26000080,"Skeleton Dragons",4,"Common"},{26000081,"Terry",4,"Champion"},{26000082,"Super Mini P.E.K.K.A",5,"Legendary"},
 {26000083,"Mother Witch",4,"Legendary"},{26000084,"Electro Spirit",1,"Common"},{26000085,"Electro Giant",7,"Epic"},
 {26000086,"Raging Prince",5,"Epic"},{26000087,"Phoenix",4,"Legendary"},
 {27000000,"Cannon",3,"Common"},{27000001,"Goblin Hut",5,"Rare"},{27000002,"Mortar",4,"Common"},
 {27000003,"Inferno Tower",5,"Rare"},{27000004,"Bomb Tower",4,"Rare"},{27000005,"Barbarian Hut",6,"Rare"},
 {27000006,"Tesla",4,"Common"},{27000007,"Elixir Collector",6,"Rare"},{27000008,"X-Bow",6,"Epic"},
 {27000009,"Tombstone",3,"Rare"},{27000010,"Furnace",4,"Rare"},{27000012,"Goblin Cage",4,"Rare"},
 {27000013,"Goblin Drill",4,"Epic"},{27000014,"Party Hut",5,"Legendary"},
 {28000000,"Fireball",4,"Rare"},{28000001,"Arrows",3,"Common"},{28000002,"Rage",2,"Epic"},
 {28000003,"Rocket",6,"Rare"},{28000004,"Goblin Barrel",3,"Epic"},{28000005,"Freeze",4,"Epic"},
 {28000006,"Mirror",1,"Epic"},{28000007,"Lightning",6,"Epic"},{28000008,"Zap",2,"Common"},
 {28000009,"Poison",4,"Epic"},{28000010,"Graveyard",5,"Legendary"},{28000011,"The Log",2,"Legendary"},
 {28000012,"Tornado",3,"Epic"},{28000013,"Clone",3,"Epic"},{28000014,"Earthquake",3,"Rare"},
 {28000015,"Barbarian Barrel",2,"Epic"},{28000016,"Heal Spirit",1,"Rare"},{28000017,"Giant Snowball",2,"Common"},
 {28000018,"Royal Delivery",3,"Common"},{28000020,"Party Rocket",5,"Legendary"},
};
static const CardInfo* card_lookup(uint32_t id){
    for(size_t i=0;i<sizeof CARDS/sizeof CARDS[0];i++) if(CARDS[i].id==id) return &CARDS[i];
    return NULL;
}

/* Karten-ID-Bereiche: Truppen 26000xxx, Gebaeude 27000xxx, Zauber 28000xxx.
 * Auch IDs, die nicht in CARDS stehen (neuere Karten), werden akzeptiert. */
static int card_id_range(uint32_t v){
    return (v>=26000000u && v<26001000u) || (v>=27000000u && v<27001000u) || (v>=28000000u && v<28001000u);
}

#define CHUNK (1u<<20)          /* 1 MiB Lesepuffer */
#define MAXREG 8192
#define LIST_MAX 40

typedef struct { uintptr_t start, end; } Region;
typedef struct { uintptr_t addr; uint32_t val; } Cand;

static pid_t      g_pid = 0;
static Region     g_reg[MAXREG];
static int        g_nreg = 0;
static uintptr_t  g_scan_lo = 0, g_scan_hi = 0;   /* 0,0 = alles */
static Cand      *g_cand = NULL;
static size_t     g_ncand = 0, g_capcand = 0;
static char       g_type = 'i';                    /* 'i' oder 'f' */
static volatile sig_atomic_t g_int = 0;
static uintptr_t  g_pos_vtable = 0;   /* libg-Base + VTABLE_OFF, bei Start berechnet */

static void on_int(int s){ (void)s; g_int = 1; }
/* v45d: Absturz sichtbar machen (vorher: Ausgabe weg, adb kehrt einfach ohne Text zurueck) */
static void on_crash(int s){
    const char *m = s==SIGSEGV ? "\n[crmem] ABSTURZ: SIGSEGV (Speicherzugriff)\n"
                  : s==SIGBUS  ? "\n[crmem] ABSTURZ: SIGBUS\n"
                  : s==SIGABRT ? "\n[crmem] ABSTURZ: SIGABRT\n"
                  : s==SIGFPE  ? "\n[crmem] ABSTURZ: SIGFPE\n" : "\n[crmem] ABSTURZ: Signal\n";
    ssize_t w=write(2, m, strlen(m)); (void)w;
    signal(s, SIG_DFL); raise(s);
}

static ssize_t rpm(uintptr_t addr, void *buf, size_t len){
    struct iovec l = { buf, len };
    struct iovec r = { (void*)addr, len };
    return process_vm_readv(g_pid, &l, 1, &r, 1, 0);
}
static int read32(uintptr_t a, uint32_t *o){ return rpm(a,o,4)==4; }
static int read64(uintptr_t a, uint64_t *o){ return rpm(a,o,8)==8; }

static pid_t find_pid(const char *name){
    DIR *d = opendir("/proc");
    if(!d) return 0;
    struct dirent *e; pid_t found = 0;
    char path[300], buf[512];
    while((e = readdir(d))){
        if(e->d_name[0] < '0' || e->d_name[0] > '9') continue;
        snprintf(path, sizeof path, "/proc/%s/cmdline", e->d_name);
        int fd = open(path, O_RDONLY);
        if(fd < 0) continue;
        ssize_t n = read(fd, buf, sizeof buf - 1);
        close(fd);
        if(n <= 0) continue;
        buf[n] = 0;                      /* cmdline: NUL-getrennt, 1. Token = Name */
        if(strcmp(buf, name) == 0){
            /* tote/Zombie-Instanz ueberspringen: nur nehmen wenn maps nicht leer */
            char mp[300]; snprintf(mp,sizeof mp,"/proc/%s/maps",e->d_name);
            FILE *mf=fopen(mp,"r");
            if(mf){ char l[128]; int ok=(fgets(l,sizeof l,mf)!=NULL); fclose(mf);
                    if(ok){ found=(pid_t)atoi(e->d_name); break; } }
        }
    }
    closedir(d);
    return found;
}

static void load_regions(void){
    g_nreg = 0;
    char path[64];
    snprintf(path, sizeof path, "/proc/%d/maps", g_pid);
    FILE *f = fopen(path, "r");
    if(!f) return;
    char line[512];
    while(fgets(line, sizeof line, f)){
        unsigned long s, e; char perms[8] = {0}; char rest[400] = {0};
        int nf = sscanf(line, "%lx-%lx %7s %*s %*s %*s %399[^\n]", &s, &e, perms, rest);
        if(nf < 3) continue;
        if(nf < 4) rest[0] = 0;
        if(perms[0]!='r' || perms[1]!='w' || perms[3]!='p') continue;
        if(strncmp(rest, "/dev/", 5) == 0) continue;
        if(g_nreg < MAXREG){ g_reg[g_nreg].start=(uintptr_t)s; g_reg[g_nreg].end=(uintptr_t)e; g_nreg++; }
    }
    fclose(f);
}

/* niedrigste Startadresse einer libg.so-Mapping = ASLR-Base der Lib */
static uintptr_t libg_base(void){
    char path[64]; snprintf(path,sizeof path,"/proc/%d/maps",g_pid);
    FILE *f=fopen(path,"r"); if(!f) return 0;
    char line[512]; uintptr_t best=0;
    while(fgets(line,sizeof line,f)){
        if(strstr(line,"libg.so")){
            unsigned long s;
            if(sscanf(line,"%lx",&s)==1 && (!best || (uintptr_t)s<best)) best=(uintptr_t)s;
        }
    }
    fclose(f);
    return best;
}

/* g_reg ist nach Adresse sortiert und ueberlappungsfrei (Reihenfolge aus /proc/pid/maps) */
static int is_ptr(uint64_t v){
    if(g_nreg<=0 || v<g_reg[0].start || v>=g_reg[g_nreg-1].end) return 0;
    int lo=0, hi=g_nreg-1;
    while(lo<=hi){
        int m=lo+(hi-lo)/2;
        if(v<g_reg[m].start) hi=m-1;
        else if(v>=g_reg[m].end) lo=m+1;
        else return 1;
    }
    return 0;
}

static void cand_reset(void){ g_ncand = 0; }
static void cand_add(uintptr_t a, uint32_t v){
    if(g_ncand == g_capcand){
        size_t nc = g_capcand ? g_capcand*2 : 1024;
        Cand *p = realloc(g_cand, nc*sizeof(Cand));
        if(!p) return;
        g_cand = p; g_capcand = nc;
    }
    g_cand[g_ncand].addr = a; g_cand[g_ncand].val = v; g_ncand++;
}

/* liefert fuer Region i den (ggf. durch g_scan_* beschnittenen) Bereich */
static int clip(int i, uintptr_t *s, uintptr_t *e){
    uintptr_t rs=g_reg[i].start, re=g_reg[i].end;
    if(g_scan_hi){
        if(re<=g_scan_lo || rs>=g_scan_hi) return 0;
        if(rs<g_scan_lo) rs=g_scan_lo;
        if(re>g_scan_hi) re=g_scan_hi;
    }
    *s=rs; *e=re; return 1;
}

static void scan_int(uint32_t target){
    cand_reset();
    unsigned char *buf = malloc(CHUNK); if(!buf) return;
    uint64_t total=0;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s,e; if(!clip(i,&s,&e)) continue;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue; total+=got;
            for(ssize_t o=0;o+4<=got;o+=4){ uint32_t v; memcpy(&v,buf+o,4); if(v==target) cand_add(a+o,v); }
        }
    }
    free(buf); g_type='i';
    printf("gescannt: %.1f MB, Treffer: %zu\n", total/1048576.0, g_ncand);
}

static void scan_float(float target){
    cand_reset();
    unsigned char *buf = malloc(CHUNK); if(!buf) return;
    uint64_t total=0;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s,e; if(!clip(i,&s,&e)) continue;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue; total+=got;
            for(ssize_t o=0;o+4<=got;o+=4){ float v; memcpy(&v,buf+o,4);
                if(v==target){ uint32_t raw; memcpy(&raw,buf+o,4); cand_add(a+o,raw); } }
        }
    }
    free(buf); g_type='f';
    printf("gescannt: %.1f MB, Treffer: %zu\n", total/1048576.0, g_ncand);
}

static void scan_range(float lo, float hi){
    cand_reset();
    unsigned char *buf = malloc(CHUNK); if(!buf) return;
    uint64_t total=0;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s,e; if(!clip(i,&s,&e)) continue;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue; total+=got;
            for(ssize_t o=0;o+4<=got;o+=4){ float v; memcpy(&v,buf+o,4);
                if(isfinite(v) && v>=lo && v<=hi){ uint32_t raw; memcpy(&raw,buf+o,4); cand_add(a+o,raw); } }
        }
    }
    free(buf); g_type='f';
    printf("floats in [%g,%g]: %zu\n", lo, hi, g_ncand);
}

static void filter_cmp(char op){
    size_t keep=0;
    for(size_t i=0;i<g_ncand;i++){
        uint32_t cur; if(!read32(g_cand[i].addr,&cur)) continue;   /* partial = raus */
        int take=0;
        if(g_type=='f'){
            float a,b; memcpy(&a,&cur,4); memcpy(&b,&g_cand[i].val,4);
            take = (op=='>')?a>b : (op=='<')?a<b : (op=='=')?a==b : a!=b;
        } else {
            int32_t ia=(int32_t)cur, ib=(int32_t)g_cand[i].val;
            take = (op=='>')?ia>ib : (op=='<')?ia<ib : (op=='=')?cur==g_cand[i].val : cur!=g_cand[i].val;
        }
        if(take){ g_cand[keep].addr=g_cand[i].addr; g_cand[keep].val=cur; keep++; }
    }
    g_ncand=keep; printf("Treffer: %zu\n", g_ncand);
}

static void narrow(const char *arg){
    size_t keep=0;
    if(g_type=='f'){
        float t=strtof(arg,NULL);
        for(size_t i=0;i<g_ncand;i++){ uint32_t cur; if(!read32(g_cand[i].addr,&cur)) continue;
            float v; memcpy(&v,&cur,4); if(v==t){ g_cand[keep].addr=g_cand[i].addr; g_cand[keep].val=cur; keep++; } }
    } else {
        uint32_t t=(uint32_t)strtoll(arg,NULL,0);
        for(size_t i=0;i<g_ncand;i++){ uint32_t cur; if(!read32(g_cand[i].addr,&cur)) continue;
            if(cur==t){ g_cand[keep].addr=g_cand[i].addr; g_cand[keep].val=cur; keep++; } }
    }
    g_ncand=keep; printf("Treffer: %zu\n", g_ncand);
}

static void list(void){
    if(g_ncand==0){ printf("keine Kandidaten\n"); return; }
    if(g_ncand>LIST_MAX){ printf("%zu Kandidaten (zu viele -- erst mit > < = c n eingrenzen)\n", g_ncand); return; }
    for(size_t i=0;i<g_ncand;i++){
        uint32_t cur; if(!read32(g_cand[i].addr,&cur)) cur=g_cand[i].val;
        float f; memcpy(&f,&cur,4);
        printf("  0x%lx  int=%d  float=%g\n",(unsigned long)g_cand[i].addr,(int32_t)cur,f);
    }
}

static void dump(uintptr_t base){
    unsigned char buf[256];
    ssize_t got = rpm(base, buf, sizeof buf);
    if(got < 8){ printf("  unlesbar\n"); return; }
    for(ssize_t o=0;o+8<=got;o+=8){
        uint64_t v; memcpy(&v,buf+o,8);
        uint32_t lo=(uint32_t)v, hi=(uint32_t)(v>>32);
        float fl,fh; memcpy(&fl,&lo,4); memcpy(&fh,&hi,4);
        printf("  +0x%03zx  %016llx  i=%d,%d  f=%g,%g%s\n",
               (size_t)o,(unsigned long long)v,(int32_t)lo,(int32_t)hi,fl,fh,
               is_ptr(v)?"  <- PTR":"");
    }
}

static void find_ptr(uintptr_t target){
    cand_reset();
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got;o+=8){ uint64_t v; memcpy(&v,buf+o,8); if(v==(uint64_t)target) cand_add(a+o,0); }
        }
    }
    free(buf); g_type='i';
    printf("Pointer auf 0x%lx: %zu\n",(unsigned long)target,g_ncand);
}

static void scan_str(const char *needle){
    size_t nl=strlen(needle);
    if(nl==0){ printf("leerer String\n"); return; }
    cand_reset();
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    uint64_t total=0;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end, a=s;
        while(a<e){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len);
            if(got<=0){ a+=CHUNK; continue; }
            total+=got;
            for(ssize_t o=0;o+(ssize_t)nl<=got;o++) if(memcmp(buf+o,needle,nl)==0) cand_add(a+o,0);
            if((size_t)got<len){ a+=CHUNK; continue; }
            a += (CHUNK>nl-1) ? (CHUNK-(nl-1)) : CHUNK;   /* Ueberlappung fuer Grenztreffer */
        }
    }
    free(buf); g_type='i';
    printf("String \"%s\": %zu Treffer\n", needle, g_ncand);
}

static void watch(uintptr_t a){
    uint32_t last=0; int have=0; g_int=0;
    printf("watch 0x%lx  (Strg+C stoppt)\n",(unsigned long)a);
    while(!g_int){
        uint32_t cur;
        if(read32(a,&cur) && (!have || cur!=last)){
            float f; memcpy(&f,&cur,4);
            printf("  0x%lx  int=%d  float=%g\n",(unsigned long)a,(int32_t)cur,f);
            last=cur; have=1;
        }
        usleep(200000);
    }
    g_int=0; printf("(watch gestoppt)\n");
}

static int valid_hand(uintptr_t base, uint32_t ids[4]);
static int g_hand_src;
static void hand(uintptr_t base){
    uint32_t elix;
    if(read32(base+OFF_ELIXIR,&elix)) printf("Elixir: %u\n", elix);
    else { printf("Player-Base unlesbar\n"); return; }
    uint32_t ids[4];
    if(!valid_hand(base,ids)){ printf("Hand nicht lesbar (oder gerade 4x dieselbe Karte)\n"); return; }
    printf("Hand (%s):\n", g_hand_src==1?"Weg Elixir-0x148 (v46)":"alter Weg +0x28");
    for(int i=0;i<4;i++){
        const CardInfo *c = card_lookup(ids[i]);
        if(c) printf("  Slot %d: %-18s  id=%u  cost=%d  (%s)\n", i, c->name, ids[i], c->cost, c->rarity);
        else  printf("  Slot %d: id=%u  (nicht in Tabelle)\n", i, ids[i]);
    }
}

/* Sucht die Positions-Komponente einer Einheit: ein Component-Pointer
   im Entity-Header, dessen +0x80 ein float im Koordinatenbereich ist
   (y, verifiziert). Gibt die Nachbarn +0x78/+0x7c/+0x84 mit aus, damit
   wir x daneben identifizieren. */
/* Position via exaktem Klassen-Pointer-Match: Objekt (Entity selbst ODER
   eine Komponente) dessen +0x70 == POS_VTABLE hat Position bei +0x78 (x)
   / +0x7c (y). Nur Heap-Reads -- braucht libg NICHT. */
static int entity_pos(uintptr_t base, float *ox, float *oy){
    unsigned char hdr[0x200];
    if(!g_pos_vtable) return 0;
    if(rpm(base,hdr,sizeof hdr)!=(ssize_t)sizeof hdr) return 0;
    uint64_t cls; memcpy(&cls,hdr+0x70,8);
    if(cls==g_pos_vtable){                   /* Inline-Layout: Entity selbst */
        memcpy(ox,hdr+0x78,4); memcpy(oy,hdr+0x7c,4); return 1;
    }
    for(size_t o=0;o+8<=sizeof hdr;o+=8){   /* sonst: Komponenten absuchen */
        uint64_t v; memcpy(&v,hdr+o,8);
        if(!is_ptr(v)) continue;
        uint64_t c70; if(!read64((uintptr_t)v+0x70,&c70)) continue;
        if(c70==g_pos_vtable){
            uint32_t xr=0,yr=0; read32((uintptr_t)v+0x78,&xr); read32((uintptr_t)v+0x7c,&yr);
            memcpy(ox,&xr,4); memcpy(oy,&yr,4); return 1;
        }
    }
    return 0;
}

/* Scannt die HP-Header-Signatur und listet alle LEBENDEN Einheiten.
   Signatur: +0x08==0, +0x0C==100, +0x10==+0x14 (maxHP dupliziert),
             0 < HP <= maxHP, maxHP plausibel. Typ-unabhaengig. */
static void ents(void){
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    int found=0;
    for(int i=0;i<g_nreg;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+0x18<=got;o+=4){
                uint32_t hp,d8,c100,mh,mh2;
                memcpy(&hp,  buf+o+0x00,4);
                memcpy(&d8,  buf+o+0x08,4);
                memcpy(&c100,buf+o+OFF_C100,4);
                memcpy(&mh,  buf+o+OFF_MAXHP,4);
                memcpy(&mh2, buf+o+0x14,4);
                if(d8==0 && c100==100 && mh==mh2 && mh>100 && mh<=200000 && hp>0 && hp<=mh){
                    uintptr_t base=a+o;
                    printf("  base=0x%lx  HP=%u/%u\n",(unsigned long)base,hp,mh);
                    float px,py;
                    if(entity_pos(base,&px,&py))
                        printf("     pos=(%.2f, %.2f)\n", px, py);
                    if(++found>=200){ printf("  ...(abgeschnitten bei 200)\n"); free(buf); return; }
                }
            }
        }
    }
    free(buf);
    printf("lebende Entities: %d\n", found);
}

/* Beobachtet eine Einheit live und meldet jeden Offset, dessen Wert
   sich aendert. Fuer eine LAUFENDE Einheit taucht so die Position auf:
   das Offset, dessen float glatt im Arena-Bereich tickt (x 0-18, y 0-32). */
static void track(uintptr_t base){
    unsigned char prev[0x200], cur[0x200];
    if(rpm(base,prev,sizeof prev)!=(ssize_t)sizeof prev){ printf("Base unlesbar\n"); return; }
    g_int=0;
    printf("track 0x%lx -- aendernde Offsets (Strg+C stoppt)\n",(unsigned long)base);
    while(!g_int){
        usleep(250000);
        if(rpm(base,cur,sizeof cur)!=(ssize_t)sizeof cur) continue;
        for(size_t o=0;o+4<=sizeof cur;o+=4){
            uint32_t a,b; memcpy(&a,prev+o,4); memcpy(&b,cur+o,4);
            if(a!=b){
                float fa,fb; memcpy(&fa,&a,4); memcpy(&fb,&b,4);
                printf("  +0x%03zx  %d -> %d    f %g -> %g\n",o,(int32_t)a,(int32_t)b,fa,fb);
            }
        }
        memcpy(prev,cur,sizeof cur);
    }
    g_int=0; printf("(track gestoppt)\n");
}

/* Automatischer Positions-Finder: sammelt die Component-Pointer einer
   Einheit, beobachtet sie (und die Entity selbst) waehrend sie LAEUFT,
   und meldet jedes Offset, dessen float sich aendert UND im Arena-Bereich
   (0.3 .. 36) liegt = x bzw. y. Entity-Base als Argument. */
static void findpos(uintptr_t ebase){
    static unsigned char cur[0x200];
    static int32_t  prevv[32][0x80];     /* 0x200/4 = 128 Offsets      */
    static int8_t   streak[32][0x80];    /* Laenge monotoner Lauf       */
    static int8_t   lastdir[32][0x80];
    unsigned char hdr[0x200];
    if(rpm(ebase,hdr,sizeof hdr)!=(ssize_t)sizeof hdr){ printf("Entity unlesbar\n"); return; }
    uintptr_t comps[32]; int nc=0;
    comps[nc++]=ebase;                         /* auch die Entity selbst */
    for(size_t o=0;o+8<=sizeof hdr && nc<32;o+=8){
        uint64_t v; memcpy(&v,hdr+o,8);
        if(is_ptr(v)){
            int dup=0; for(int k=0;k<nc;k++) if(comps[k]==(uintptr_t)v) dup=1;
            if(!dup) comps[nc++]=(uintptr_t)v;
        }
    }
    memset(streak,0,sizeof streak); memset(lastdir,0,sizeof lastdir);
    for(int k=0;k<nc;k++){
        if(rpm(comps[k],cur,0x200)==(ssize_t)0x200)
            for(int o=0;o<0x80;o++) memcpy(&prevv[k][o],cur+o*4,4);
        else for(int o=0;o<0x80;o++) prevv[k][o]=0;
    }
    g_int=0;
    printf("findpos: beobachte %d Objekte -- Einheit LAUFEN lassen (Strg+C stoppt)\n", nc);
    printf("  (meldet Werte die ueber >=6 Ticks in gleiche Richtung laufen)\n");
    int ticks=0;
    while(!g_int && ticks<80){
        usleep(200000); ticks++;
        for(int k=0;k<nc;k++){
            if(rpm(comps[k],cur,0x200)!=(ssize_t)0x200) continue;
            for(int o=0;o<0x80;o++){
                int32_t b; memcpy(&b,cur+o*4,4);
                int32_t a=prevv[k][o];
                if(b!=a){
                    int dir=(b>a)?1:-1;
                    if(dir==lastdir[k][o]){ if(streak[k][o]<100) streak[k][o]++; }
                    else { streak[k][o]=1; lastdir[k][o]=(int8_t)dir; }
                    if(streak[k][o]==6){
                        float fb; memcpy(&fb,&b,4);
                        printf("  KANDIDAT obj 0x%lx +0x%03x : int=%d (d=%d/Tick) float=%g -- %s\n",
                               (unsigned long)comps[k], o*4, b, b-a, fb, dir>0?"steigt":"faellt");
                    }
                    prevv[k][o]=b;
                }
            }
        }
    }
    g_int=0;
    printf("(findpos fertig)\n");
}

/* Schreibt eine Speicher-Region in eine Datei (fuer Ghidra-Dump der
   geladenen, entschluesselten Lib). Luecken werden mit 0 gefuellt, damit
   die Datei-Offsets exakt den RAM-Offsets entsprechen (Ghidra-Base). */
static void savefile(uintptr_t start, uintptr_t end, const char *path){
    if(end<=start){ printf("end <= start\n"); return; }
    FILE *f=fopen(path,"wb"); if(!f){ printf("kann '%s' nicht schreiben\n",path); return; }
    unsigned char *buf=malloc(CHUNK); if(!buf){ fclose(f); return; }
    uint64_t total=0; int gaps=0;
    for(uintptr_t a=start;a<end;a+=CHUNK){
        size_t len=(end-a)<CHUNK?(size_t)(end-a):CHUNK;
        ssize_t got=rpm(a,buf,len);
        if(got<=0){ memset(buf,0,len); gaps++; }
        else if((size_t)got<len){ memset(buf+got,0,len-got); total+=got; }
        else total+=got;
        fwrite(buf,1,len,f);
    }
    free(buf); fclose(f);
    printf("geschrieben: %s  (%.1f MB gelesen, %d Luecken genullt)\n",
           path, total/1048576.0, gaps);
}

/* prueft 4 Hand-IDs an einer Base; gibt 1 zurueck wenn alle in CARDS */
/* Echte Hand (per handfind in Replays gefunden, beide Spieler, Build dieser Session):
 *   Zeiger bei Spieler-0x210 -> Objekt H; bei H+0xC0 stehen 4 Zeiger (Stride 8)
 *   direkt auf die Karten-Statik; Statik+0x40 = Karten-ID.
 * Der alte Weg (+0x28 -> Records, Stride 0x20) zeigt im Replay nur zeitweise die
 * Hand (danach 4x dieselbe Karte) -> nur noch Rueckfall, und nur mit 4 verschiedenen. */
#define OFF_HAND_HOLDER  (-0x210)   /* bis Build vor 17.456.261206 -- nicht mehr benutzt */
#define OFF_HAND_INLINE  0xC0       /* bis Build vor 17.456.261206 -- nicht mehr benutzt */
/* v46, versionName 17.456.261206 (gemessen 2026-12-02 mit handscan + Elixir-Suche):
 *   Halter-Objekt H: +0 = libg+PL_CLASS_VT, +0x118 = Hand (4 Zeiger, Stride 8, direkt auf die
 *   Karten-Statik), +0x260 = Elixir (int). Spieler-Base bleibt die Elixir-Adresse (OFF_ELIXIR 0)
 *   -> Hand liegt bei Spieler-Base - 0x148, OHNE Zeiger dazwischen.
 *   Belege: Hand/+0x118/Klasse in 2 Matches gleich; Elixir +0x260 in 1 Match (Werte 5 -> passt).  */
#define PL_CLASS_VT      0x1B29208UL
#define PL_H_ELIXIR      0x260
#define OFF_HAND_FROM_ELX (-0x148)
static int ids_distinct(const uint32_t a[4]){
    for(int i=0;i<4;i++) for(int j=i+1;j<4;j++) if(a[i]==a[j]) return 0;
    return 1;
}
static int hand_new(uintptr_t base, uint32_t ids[4]){
    uint64_t st[4];
    if(rpm(base+(intptr_t)OFF_HAND_FROM_ELX,st,sizeof st)!=(ssize_t)sizeof st) return 0;   /* partial = Fehler */
    for(int i=0;i<4;i++){
        if(!is_ptr(st[i])) return 0;
        uint32_t id; if(!read32((uintptr_t)st[i]+OFF_CARD_ID,&id) || !card_id_range(id)) return 0;
        ids[i]=id;
    }
    return ids_distinct(ids);
}
static int hand_old(uintptr_t base, uint32_t ids[4]){
    uint64_t arr; if(!read64(base+OFF_HAND_ARR,&arr)) return 0;
    for(int i=0;i<4;i++){
        uint64_t stat; if(!read64((uintptr_t)arr+(uintptr_t)i*CARD_STRIDE+OFF_REC_STATIC,&stat)) return 0;
        uint32_t id; if(!read32((uintptr_t)stat+OFF_CARD_ID,&id)) return 0;
        if(!card_id_range(id)) return 0;
        ids[i]=id;
    }
    return ids_distinct(ids);
}
static int g_hand_src=0;    /* 1 = neuer Weg, 2 = alter Weg (fuer Statusanzeige) */
static int valid_hand(uintptr_t base, uint32_t ids[4]){
    if(hand_new(base,ids)){ g_hand_src=1; return 1; }
    if(hand_old(base,ids)){ g_hand_src=2; return 1; }
    return 0;
}

/* Player-Base: Elixir 0..10 bei +0x00 UND lesbare Hand (= eigener Spieler) */
static uintptr_t find_player(void){
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    uintptr_t res=0;
    for(int i=0;i<g_nreg && !res;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && !res;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+0x30<=got;o+=4){
                uint32_t v; memcpy(&v,buf+o,4);
                if(v>10) continue;
                /* Vorfilter: erster Hand-Zeiger (v46: Base-0x148) oder alter Weg +0x28 muss ein Zeiger sein */
                uint64_t h0=0, arr; memcpy(&arr,buf+o+OFF_HAND_ARR,8);
                if(o+OFF_HAND_FROM_ELX>=0) memcpy(&h0,buf+o+OFF_HAND_FROM_ELX,8);
                else if(!read64(a+o+(intptr_t)OFF_HAND_FROM_ELX,&h0)) h0=0;
                if((h0<0x10000 || !is_ptr(h0)) && (arr<0x10000 || !is_ptr(arr))) continue;
                uint32_t ids[4];
                if(valid_hand(a+o,ids)){ res=a+o; break; }
            }
        }
    }
    free(buf); return res;
}

/* Tap-Stub -- echte Eingabe spaeter via minitouch-Socket oder `input tap`.
   Braucht Screen-Koordinaten (aus Welt-Position), darum erst Stub. */
static void tap(int sx,int sy){ (void)sx;(void)sy; /* TODO minitouch */ }

/* Bot-Grundschleife: liest Elixir+Hand, entscheidet (vorerst simpel),
   Tap als Stub. Einheiten/Position/Team kommen danach dazu. */
static void bot(void){
    printf("suche Player-Base...\n");
    uintptr_t pb=find_player();
    if(!pb){ printf("keine Player-Base gefunden -- im Match?\n"); return; }
    printf("Player-Base=0x%lx\n",(unsigned long)pb);
    g_int=0;
    while(!g_int){
        uint32_t elix=0; read32(pb+OFF_ELIXIR,&elix);
        uint64_t arr=0; read64(pb+OFF_HAND_ARR,&arr);
        int cheapcost=99; const char *cheapname="?";
        printf("\nElixir=%u  Hand=[",elix);
        for(int i=0;i<4 && arr;i++){
            uint64_t stat; if(!read64((uintptr_t)arr+(uintptr_t)i*CARD_STRIDE+OFF_REC_STATIC,&stat)) continue;
            uint32_t id=0; read32((uintptr_t)stat+OFF_CARD_ID,&id);
            const CardInfo *c=card_lookup(id);
            if(c){ printf("%s%s(%d)", i?", ":"", c->name, c->cost);
                   if(c->cost<cheapcost){ cheapcost=c->cost; cheapname=c->name; } }
        }
        printf("]\n");
        if((int)elix>=10 && cheapcost<99){
            printf("-> ENTSCHEIDUNG: spiele %s (%d)  [Tap-Stub -- braucht Position-Mapping]\n",cheapname,cheapcost);
            tap(0,0);
        } else {
            printf("-> warten\n");
        }
        sleep(1);
    }
    g_int=0; printf("(bot gestoppt)\n");
}

/* =====================================================================
 *  collect -- Trainingsdaten-Sammler (eigene Matches UND Replays)
 *  Pro Tick eine JSON-Zeile: Zeit, Elixir beider Spieler, eigene Hand
 *  (falls lesbar), alle lebenden Einheiten mit Signatur + gelernter
 *  Position (findpos-Prinzip, pro Einheit kontinuierlich).
 * ===================================================================== */
#define PL_OFF20   0x19AC1F8UL   /* Player-Objekt [+0x20] == libg+... (2 Matches beobachtet) */
#define PL_OFFC0   0x1A92590UL   /* Player-Objekt [+0xC0] == libg+...                     */
#define LIBG_SPAN  0x2000000UL
static uintptr_t g_libg = 0;
static long mono_ms(void){
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    return ts.tv_sec*1000L+ts.tv_nsec/1000000L;
}

static uint64_t rel_libg(uint64_t v){
    return (g_libg && v>=g_libg && v<g_libg+LIBG_SPAN) ? (v-g_libg) : 0;
}

/* Player-Objekte per Signatur. v46: Objekt mit Klasse libg+PL_CLASS_VT, Spieler-Base = +0x260.
   Rueckfall: alte Signatur (Elixir bei +0, libg-Pointer bei +0x20/+0xC0, Build vor 17.456.261206) */
static int find_players(uintptr_t *out, int max){
    if(!g_libg) return 0;
    uint64_t want20=g_libg+PL_OFF20, wantC0=g_libg+PL_OFFC0, wantH=g_libg+PL_CLASS_VT;
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    int n=0;
    for(int i=0;i<g_nreg && n<max;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && n<max;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got && n<max;o+=8){
                uint64_t vt; memcpy(&vt,buf+o,8);
                if(vt==wantH){                                  /* v46: H+0 = Klasse, Elixir bei H+0x260 */
                    uintptr_t pb=a+o+PL_H_ELIXIR; uint32_t e2;
                    if(read32(pb,&e2) && e2<=10){
                        int dup=0; for(int k=0;k<n;k++) if(out[k]==pb) dup=1;
                        if(!dup) out[n++]=pb;
                    }
                    continue;
                }
                if(o+0xC8>got) continue;
                uint64_t p20,pc0; uint32_t el;
                memcpy(&p20,buf+o+0x20,8); if(p20!=want20) continue;
                memcpy(&pc0,buf+o+0xC0,8); if(pc0!=wantC0) continue;
                memcpy(&el,buf+o,4);       if(el>10) continue;
                int dup=0; for(int k=0;k<n;k++) if(out[k]==a+o) dup=1;
                if(!dup) out[n++]=a+o;
            }
        }
    }
    free(buf); return n;
}

/* Diagnose: player-aehnliche Objekte LOCKER finden (Elixir 0..10 bei +0,
 * libg-Pointer bei +0x20 UND +0xC0). Zeigt die Klassen-Konstanten libg-relativ,
 * damit der Gegner (andere Klasse als der eigene Spieler) sichtbar wird.      */
static void plscan_cmd(void){
    fprintf(stderr,"plscan: suche eigenen Spieler ueber die Hand (kann ~30 s dauern) ...\n");
    uintptr_t own=find_player();
    if(own) printf("eigener Spieler: 0x%lx  (+0x20=%#lx  +0xC0=%#lx libg-rel)\n",
        (unsigned long)own,
        (unsigned long)({uint64_t v=0;read64(own+0x20,&v);rel_libg(v);}),
        (unsigned long)({uint64_t v=0;read64(own+0xC0,&v);rel_libg(v);}));
    printf("Kandidaten (Elixir<=10, libg-Ptr @ +0x20 und +0xC0):\n");
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    int n=0;
    for(int i=0;i<g_nreg && n<40;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && n<40;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+0xC8<=got && n<40;o+=8){
                uint32_t el; memcpy(&el,buf+o,4); if(el>10) continue;
                uint64_t p20,pc0; memcpy(&p20,buf+o+0x20,8); memcpy(&pc0,buf+o+0xC0,8);
                uint64_t r20=rel_libg(p20), rc0=rel_libg(pc0);
                if(!r20 || !rc0) continue;                 /* beide Klassen-Ptr muessen in libg zeigen */
                uint32_t ids[4]; int hand=valid_hand(a+o,ids);
                printf("  0x%lx  Elixir=%u  +0x20=%#lx  +0xC0=%#lx  %s\n",
                       (unsigned long)(a+o),el,(unsigned long)r20,(unsigned long)rc0,
                       hand?"<- Hand lesbar":"");
                n++;
            }
        }
    }
    printf("(%d Kandidaten; die Konstanten des Gegners schick mir)\n",n);
    free(buf);
}

/* ===== Gegner ueber Rueck-Referenzen finden =====
 * Idee: irgendein Objekt (Match/Battle) haelt Pointer auf BEIDE Spieler, meist
 * nebeneinander ([p0, p1] oder im selben Struct). Also: suche Pointer auf den
 * eigenen Spieler (auch auf den Anfang eines umschliessenden Objekts, Delta
 * bis 0x200), und pruefe die Nachbar-Slots auf ein zweites Spieler-Objekt.     */
typedef struct { uintptr_t opp, ref; long delta; int slot; int score; } Sib;
static long g_deltas[8]; static int g_ndelta=0;   /* gesehene Abstaende own - Container */

/* Layout-Fingerabdruck: jede 8-Byte-Zelle in 0..0x100 grob klassifiziert.
 * Gleiche Klasse => sehr aehnliches Muster. Rueckgabe 0..100 (% gleiche Zellen),
 * 0 wenn kein Elixir 0..10 bei +0.                                            */
static int cell_class(uint64_t v){
    if(v==0) return 0;
    if(rel_libg(v)) return 1;          /* Pointer in libg (vtable/Klasse) */
    if(is_ptr(v)) return 2;            /* Heap-Pointer */
    if(v<0x10000) return 3;            /* kleine Zahl */
    return 4;                          /* sonstiges (Floats, Hashes) */
}
static int player_like(uintptr_t p, uintptr_t own){
    unsigned char A[0x100],B[0x100];
    if(rpm(p,A,sizeof A)!=(ssize_t)sizeof A || rpm(own,B,sizeof B)!=(ssize_t)sizeof B) return 0;
    uint32_t el; memcpy(&el,A,4); if(el>10) return 0;
    int same=0, nonzero=0;
    for(int o=8;o<0x100;o+=8){                       /* +0 ist Elixir, ueberspringen */
        uint64_t x,y; memcpy(&x,A+o,8); memcpy(&y,B+o,8);
        int cx=cell_class(x), cy=cell_class(y);
        if(cx||cy) nonzero++;
        if(cx==cy && (cx||cy)) same++;
    }
    if(nonzero<6) return 0;                          /* fast leer = kein Objekt */
    return same*100/nonzero;
}

static int find_siblings(uintptr_t own, Sib *out, int max, int verbose){
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    int n=0, refs=0; g_ndelta=0;
    for(int i=0;i<g_nreg && n<max;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && n<max;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got && n<max;o+=8){
                uint64_t v; memcpy(&v,buf+o,8);
                if(v>own || own-v>0x200) continue;       /* zeigt auf own oder kurz davor */
                long delta=(long)(own-v);
                uintptr_t ref=a+o; refs++;
                { int seen=0; for(int q=0;q<g_ndelta;q++) if(g_deltas[q]==delta) seen=1;
                  if(!seen && g_ndelta<8) g_deltas[g_ndelta++]=delta; }
                if(verbose && refs<=12) printf("  Ref @0x%lx -> own-0x%lx\n",(unsigned long)ref,(unsigned long)delta);
                for(int k=-4;k<=4 && n<max;k++){          /* Nachbar-Slots +-0x20 */
                    if(!k) continue;
                    uint64_t nb; if(!read64(ref+(intptr_t)k*8,&nb) || !is_ptr(nb)) continue;
                    uintptr_t cand=(uintptr_t)nb+(uintptr_t)delta;
                    if(cand==own) continue;
                    int sc=player_like(cand,own); if(sc<70) continue;  /* >=70 % gleiches Layout */
                    int dup=0; for(int q=0;q<n;q++) if(out[q].opp==cand){ dup=1; if(sc>out[q].score) out[q].score=sc; }
                    if(dup) continue;
                    Sib sb={cand,ref,delta,k,sc}; out[n++]=sb;
                }
            }
        }
    }
    if(verbose) printf("  (%d Rueck-Referenzen auf den eigenen Spieler)\n",refs);
    free(buf); return n;
}

/* Der Elixir-Block sitzt IN einem groesseren Objekt (Container = own - delta).
 * Hat der Container bei +0 eine vtable in libg, sind alle Objekte mit derselben
 * vtable Instanzen derselben Klasse -> der Gegner ist eine davon.             */
static int find_by_vtable(uintptr_t own, long delta, Sib *out, int max, int verbose){
    uintptr_t cont=own-(uintptr_t)delta;
    uint64_t vt=0; if(!read64(cont,&vt) || !rel_libg(vt)){
        if(verbose) printf("  Container own-0x%lx: keine vtable bei +0 (0x%lx)\n",(unsigned long)delta,(unsigned long)vt);
        return 0; }
    if(verbose) printf("  Container own-0x%lx: vtable libg+%#lx -> suche alle Instanzen\n",
                       (unsigned long)delta,(unsigned long)rel_libg(vt));
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    int n=0, inst=0;
    for(int i=0;i<g_nreg && n<max;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && n<max;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got && n<max;o+=8){
                uint64_t v; memcpy(&v,buf+o,8); if(v!=vt) continue;
                uintptr_t c2=a+o; inst++;
                if(c2==cont) continue;
                uintptr_t cand=c2+(uintptr_t)delta;
                uint32_t el; if(!read32(cand,&el)) continue;
                int sc=player_like(cand,own);
                if(verbose) printf("    Instanz 0x%lx -> +0x%lx Elixir=%u Score=%d\n",
                                   (unsigned long)c2,(unsigned long)delta,el,sc);
                if(el>10 || sc<50) continue;
                Sib sb={cand,c2,delta,0,sc}; out[n++]=sb;
            }
        }
    }
    if(verbose) printf("  (%d Instanzen dieser Klasse inkl. eigener)\n",inst);
    free(buf); return n;
}

/* eigener Spieler (Hand lesbar) + bester Gegner-Kandidat; ersetzt die starre Signatur */
static int find_both(uintptr_t out[2]){
    /* Nach einem Replay-Wechsel liegen alte Spieler-Objekte (Elixir 0, Hand
       unlesbar) noch im Speicher. Darum: alle Signatur-Treffer holen und die
       mit lesbarer Hand bevorzugen, dann nach Adresse sortieren (stabil).    */
    uintptr_t sig[8]; int ns=find_players(sig,8);
    /* Mehr als 2 Spieler-Objekte = alte vom letzten Replay liegen noch herum.
       Lebendig ist, wessen Elixir oder Hand sich in ~3 s aendert (oder volles
       Elixir 10 hat und noch nicht ausgeschieden ist). Tote nach hinten.     */
    if(ns>2){
        uint32_t e0[8], h0[8][4]; int hv0[8];
        for(int i=0;i<ns;i++){ e0[i]=99; read32(sig[i],&e0[i]); hv0[i]=valid_hand(sig[i],h0[i]); }
        usleep(3000000);   /* Elixir laedt ~1 pro 2.8 s -> in 3 s sieht man es */
        int live[8], nl=0, dead[8], nd=0;
        for(int i=0;i<ns;i++){
            uint32_t e1=99, h1[4]; read32(sig[i],&e1); int hv1=valid_hand(sig[i],h1);
            int ch = (e1!=e0[i]) || (hv0[i]!=hv1) || (hv1 && memcmp(h0[i],h1,sizeof h1));
            if(ch) live[nl++]=i; else dead[nd++]=i;
        }
        if(nl>0){
            uintptr_t tmp[8]; int k=0;
            for(int i=0;i<nl;i++) tmp[k++]=sig[live[i]];
            for(int i=0;i<nd;i++) if(e0[dead[i]]==10) tmp[k++]=sig[dead[i]];   /* wartet bei vollem Elixir */
            for(int i=0;i<nd;i++) if(e0[dead[i]]!=10) tmp[k++]=sig[dead[i]];
            memcpy(sig,tmp,sizeof(uintptr_t)*ns);
            /* nur die lebendigen behalten, wenn es mindestens 2 gibt */
            if(nl>=2) ns=nl;
        }
    }
    uintptr_t good[8]; int ng=0, rest[8], nr=0;
    for(int i=0;i<ns;i++){ uint32_t ids[4]; if(valid_hand(sig[i],ids)) good[ng++]=sig[i]; else rest[nr++]=i; }
    if(ng>=2){
        out[0]=good[0]; out[1]=good[1];
        if(out[1]<out[0]){ uintptr_t t=out[0]; out[0]=out[1]; out[1]=t; }
        return 2;
    }
    uintptr_t own=ng? good[0] : 0;
    if(!own) for(int k=0;k<nr && !own;k++){ uint32_t el=0;      /* lebendes Objekt (Elixir>0) vor altem */
        if(read32(sig[rest[k]],&el) && el>0 && el<=10) own=sig[rest[k]]; }
    if(!own && ns) own=sig[0];
    if(!own) own=find_player();       /* letzter Ausweg; kann im Menue das Deck-Objekt treffen */
    if(!own) return 0;
    out[0]=own;
    /* zweites Signatur-Objekt ohne Hand nur, wenn es Elixir hat: alte Objekte
       vom vorherigen Replay stehen auf 0 und duerfen nicht genommen werden */
    for(int k=0;k<nr;k++){ uint32_t el=0;
        if(sig[rest[k]]!=own && read32(sig[rest[k]],&el) && el>0 && el<=10){ out[1]=sig[rest[k]]; return 2; } }
    Sib sb[16]; int n=find_siblings(own,sb,16,0);
    for(int d=0; d<g_ndelta && n==0; d++) n=find_by_vtable(own,g_deltas[d],sb,16,0);
    int best=-1; for(int i=0;i<n;i++) if(best<0 || sb[i].score>sb[best].score) best=i;
    if(best<0) return 1;
    out[1]=sb[best].opp; return 2;
}

static void plref_cmd(void){
    uintptr_t sig[4]; int ns=find_players(sig,4);
    uintptr_t own=0;
    for(int i=0;i<ns && !own;i++){ uint32_t ids[4]; if(valid_hand(sig[i],ids)) own=sig[i]; }
    if(!own && ns>0) own=sig[0];
    if(!own) own=find_player();
    if(!own){ printf("kein eigener Spieler gefunden -- im Match?\n"); return; }
    uint64_t a=0,c=0; read64(own+0x20,&a); read64(own+0xC0,&c);
    uint32_t el=0; read32(own,&el);
    printf("eigener Spieler: 0x%lx  Elixir=%u  +0x20 libg-rel=%#lx  +0xC0 libg-rel=%#lx  (Signatur-Treffer: %d)\n",
           (unsigned long)own,el,(unsigned long)rel_libg(a),(unsigned long)rel_libg(c),ns);
    Sib sb[16]; int n=find_siblings(own,sb,16,1);
    printf("Gegner-Kandidaten (Score = %% gleiches Speicher-Layout wie eigener Spieler, ab 70):\n");
    for(int i=0;i<n;i++){
        uint32_t e2=0; read32(sb[i].opp,&e2);
        printf("  0x%lx  Elixir=%u  Score=%d  (Ref 0x%lx, Slot %+d, Delta 0x%lx)\n",
               (unsigned long)sb[i].opp,e2,sb[i].score,(unsigned long)sb[i].ref,sb[i].slot,(unsigned long)sb[i].delta);
    }
    if(!n){
        printf("  ueber Nachbar-Pointer keine -- Instanz-Scan ueber die Container-vtable:\n");
        Sib s2[16]; int m=0;
        for(int d=0; d<g_ndelta; d++) m+=find_by_vtable(own,g_deltas[d],s2+m,16-m,1);
        for(int i=0;i<m;i++){ uint32_t e2=0; read32(s2[i].opp,&e2);
            printf("  => Gegner? 0x%lx  Elixir=%u  Score=%d  (Container 0x%lx)\n",
                   (unsigned long)s2[i].opp,e2,s2[i].score,(unsigned long)s2[i].ref); }
        if(!m) printf("  keine -- schick mir diese Ausgabe\n");
    }
}

/* Alle Objekte mit Elixir 0..10 bei +0 UND gueltiger Hand bei +0x28 auflisten.
 * Im Replay sind beide Haende sichtbar -> beide Spieler sollten hier auftauchen. */
static void hands_cmd(void){
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    int n=0;
    printf("Objekte mit Elixir<=10 und lesbarer Hand:\n");
    for(int i=0;i<g_nreg && n<24;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && n<24;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+0x30<=got && n<24;o+=4){
                uint32_t v; memcpy(&v,buf+o,4); if(v>10) continue;
                uint64_t arr; memcpy(&arr,buf+o+OFF_HAND_ARR,8); if(!is_ptr(arr)) continue;
                uint32_t ids[4]; if(!valid_hand(a+o,ids)) continue;
                uint64_t c20=0,cc0=0,c1e0=0; read64(a+o+0x20,&c20); read64(a+o+0xC0,&cc0);
                read64(a+o-0x1e0,&c1e0);
                printf("  0x%lx  Elixir=%u  Hand=[",(unsigned long)(a+o),v);
                for(int k=0;k<4;k++){ const CardInfo *c=card_lookup(ids[k]);
                    if(c) printf("%s%s",k?", ":"",c->name); else printf("%s#%u",k?", ":"",ids[k]); }
                printf("]  +0x20=%#lx +0xC0=%#lx  vt(-0x1e0)=%#lx\n",
                       (unsigned long)rel_libg(c20),(unsigned long)rel_libg(cc0),(unsigned long)rel_libg(c1e0));
                n++;
            }
        }
    }
    printf("(%d Treffer)\n",n);
    free(buf);
}

/* ===== handwatch: die ECHTE Hand finden =====
 * Im Replay liefert +0x28 nur zeitweise die Hand (danach 4x dieselbe Karte).
 * Hier werden alle Array-Pfade rund um das Spieler-Objekt durchprobiert
 * (Tiefe 1 und 2, verschiedene Record-Groessen) und ueber einige Sekunden
 * beobachtet. Die echte Hand: immer 4 verschiedene Karten, und bei einem
 * Wechsel geht genau EINE Karte raus.                                      */
typedef struct { int pl; int depth; int o1, o2; int stride, so, mode;
                 int samples, good, changes, one; uint32_t last[4]; char nm[4][20]; } HCand;
#define MAXHC 512
static HCand g_hc[MAXHC]; static int g_nhc=0;

static int hc_read(uintptr_t base, const HCand *c, uint32_t ids[4]){
    uint64_t arr;
    if(!read64(base+(intptr_t)c->o1,&arr) || !is_ptr(arr)) return 0;
    if(c->depth==2){ if(!read64((uintptr_t)arr+(uintptr_t)c->o2,&arr) || !is_ptr(arr)) return 0; }
    for(int i=0;i<4;i++){
        uint64_t e; if(!read64((uintptr_t)arr+(uintptr_t)(i*c->stride+c->so),&e) || !is_ptr(e)) return 0;
        uint64_t st=e;
        if(c->mode==1){ if(!read64((uintptr_t)e,&st) || !is_ptr(st)) return 0; }
        uint32_t id; if(!read32((uintptr_t)st+OFF_CARD_ID,&id) || !card_id_range(id)) return 0;
        ids[i]=id;
    }
    return 1;
}
static int distinct4(const uint32_t a[4]){
    for(int i=0;i<4;i++) for(int j=i+1;j<4;j++) if(a[i]==a[j]) return 0;
    return 1;
}
static void hc_try(int pl, uintptr_t base, int depth, int o1, int o2){
    static const int strides[]={0x8,0x10,0x18,0x20,0x28,0x30,0x38,0x40};
    for(size_t si=0;si<sizeof strides/sizeof strides[0];si++)
    for(int so=0;so<=0x18 && so<strides[si];so+=8)
    for(int mode=0;mode<2;mode++){
        if(g_nhc>=MAXHC) return;
        HCand c={0}; c.pl=pl; c.depth=depth; c.o1=o1; c.o2=o2; c.stride=strides[si]; c.so=so; c.mode=mode;
        uint32_t ids[4]; if(!hc_read(base,&c,ids) || !distinct4(ids)) continue;
        memcpy(c.last,ids,sizeof ids); g_hc[g_nhc++]=c;
    }
}
static void handwatch_cmd(int secs){
    if(secs<=0) secs=40;
    uintptr_t pl[2]={0,0}; int npl=find_both(pl);
    if(!npl){ printf("keine Spieler gefunden\n"); return; }
    g_nhc=0;
    for(int p=0;p<npl;p++){
        uintptr_t b=pl[p];
        for(int o1=-0x200;o1<0x400;o1+=8){                 /* Tiefe 1: Pointer im Spieler-Objekt */
            uint64_t v; if(!read64(b+(intptr_t)o1,&v) || !is_ptr(v)) continue;
            hc_try(p,b,1,o1,0);
            for(int o2=0;o2<0x100;o2+=8){                  /* Tiefe 2: Pointer im Ziel-Objekt */
                uint64_t w; if(!read64((uintptr_t)v+(uintptr_t)o2,&w) || !is_ptr(w)) continue;
                hc_try(p,b,2,o1,o2);
            }
        }
    }
    printf("handwatch: %d Spieler, %d Kandidaten-Pfade mit 4 verschiedenen Karten. Beobachte %d s ...\n",npl,g_nhc,secs);
    printf("(im Replay laufen lassen, waehrend gespielt wird)\n"); fflush(stdout);
    g_int=0;
    for(int k=0;k<secs*4 && !g_int;k++){
        for(int i=0;i<g_nhc;i++){
            HCand *c=&g_hc[i]; uint32_t ids[4]; c->samples++;
            if(!hc_read(pl[c->pl],c,ids) || !distinct4(ids)) continue;
            c->good++;
            if(memcmp(ids,c->last,sizeof ids)){
                int gone=0; for(int a=0;a<4;a++){ int f=0; for(int q=0;q<4;q++) if(c->last[a]==ids[q]) f=1; if(!f) gone++; }
                c->changes++; if(gone==1) c->one++;
                memcpy(c->last,ids,sizeof ids);
            }
        }
        usleep(250000);
    }
    /* Rangliste: oft gueltig, viele Ein-Karten-Wechsel */
    for(int i=0;i<g_nhc;i++) for(int j=i+1;j<g_nhc;j++){
        HCand *a=&g_hc[i],*b=&g_hc[j];
        long sa=(long)a->one*100+(long)a->good*100/(a->samples?a->samples:1);
        long sb=(long)b->one*100+(long)b->good*100/(b->samples?b->samples:1);
        if(sb>sa){ HCand t=*a; *a=*b; *b=t; }
    }
    printf("Beste Pfade (P=Spieler, gueltig=%% Proben mit 4 verschiedenen Karten, 1er-Wechsel = echte Zuege):\n");
    int shown=0;
    for(int i=0;i<g_nhc && shown<15;i++){
        HCand *c=&g_hc[i]; if(!c->changes) continue;
        printf("  P%d  Tiefe %d  [+%s0x%X]%s  Stride 0x%X  Feld +0x%X  %s  gueltig %3d%%  Wechsel %d  davon 1er %d  jetzt:",
               c->pl,c->depth,c->o1<0?"-":"",c->o1<0?-c->o1:c->o1,
               c->depth==2?"":"", c->stride,c->so,c->mode?"Record->Statik":"direkt Statik",
               c->good*100/(c->samples?c->samples:1),c->changes,c->one);
        if(c->depth==2) printf(" (dann [+0x%X])",c->o2);
        for(int a=0;a<4;a++){ const CardInfo *ci=card_lookup(c->last[a]); if(ci) printf(" %s,",ci->name); else printf(" #%u,",c->last[a]); }
        printf("\n"); shown++;
    }
    if(!shown) printf("  keiner hat sich veraendert -- lief ein Replay mit Zuegen?\n");
}

/* ===== pathto: Pointer-Kette vom Spieler-Objekt zu einer Adresse =====
 * Rueckwaerts-Suche: wer zeigt (bis 0x200 davor) auf das Ziel, wer zeigt auf
 * den, ... bis ein Zeiger im Spieler-Objekt (+-0x800) liegt. Ergebnis ist eine
 * feste Offset-Kette, die in jedem Match gleich bleibt (Adressen nicht).      */
typedef struct { uintptr_t addr; long delta; int parent; } RNode;
#define MAXRN 4096
static RNode g_rn[MAXRN];

static int pathto_run(uintptr_t target, const uintptr_t *pl, int npl, int maxlev, int verbose,
                      long *chain_out, int *chain_len, int *chain_pl){
    int nn=0; g_rn[nn].addr=target; g_rn[nn].delta=0; g_rn[nn].parent=-1; nn++;
    int lev_start=0, lev_end=1, found=0;
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    for(int lev=1; lev<=maxlev && !found && lev_start<lev_end; lev++){
        int added=0;
        for(int i=0;i<g_nreg && !found && added<48;i++){
            uintptr_t s0=g_reg[i].start,e=g_reg[i].end;
            for(uintptr_t a=s0;a<e && !found && added<48;a+=CHUNK){
                size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
                ssize_t got=rpm(a,buf,len); if(got<=0) continue;
                for(ssize_t o=0;o+8<=got && !found && added<48;o+=8){
                    uint64_t v; memcpy(&v,buf+o,8);
                    for(int f=lev_start; f<lev_end; f++){
                        uintptr_t t=g_rn[f].addr;
                        if(v>t || t-v>0x200) continue;
                        uintptr_t ref=a+o;
                        int dup=0; for(int q=0;q<nn;q++) if(g_rn[q].addr==ref){ dup=1; break; }
                        if(dup || nn>=MAXRN) break;
                        g_rn[nn].addr=ref; g_rn[nn].delta=(long)(t-v); g_rn[nn].parent=f; nn++; added++;
                        for(int p=0;p<npl;p++){
                            long rel=(long)ref-(long)pl[p];
                            if(rel>-0x800 && rel<0x800){
                                /* Kette: Spieler+rel -> lesen +delta -> lesen +delta ... -> Ziel */
                                int k=0; chain_out[k++]=rel;
                                for(int x=nn-1; g_rn[x].parent>=0; x=g_rn[x].parent) chain_out[k++]=g_rn[x].delta;
                                *chain_len=k; *chain_pl=p; found=1;
                                if(verbose){
                                    printf("      PFAD (P%d): Spieler%s0x%lx",p,rel<0?"-":"+",(unsigned long)(rel<0?-rel:rel));
                                    for(int q=1;q<k;q++) printf(" -> lesen +0x%lx",(unsigned long)chain_out[q]);
                                    printf("  = Ziel\n");
                                }
                                break;
                            }
                        }
                        break;
                    }
                }
            }
        }
        if(verbose && !found) printf("      Ebene %d: %d neue Zeiger\n",lev,added);
        lev_start=lev_end; lev_end=nn;
    }
    free(buf);
    return found;
}

/* Kette anwenden: a=Spieler+c0; dann a=read(a)+c1; ... -> Zieladresse */
static uintptr_t chain_apply(uintptr_t base, const long *c, int n){
    uintptr_t a=base+(intptr_t)c[0];
    for(int i=1;i<n;i++){ uint64_t v; if(!read64(a,&v) || !is_ptr(v)) return 0; a=(uintptr_t)v+(uintptr_t)c[i]; }
    return a;
}

/* ===== handfind: echte Hand ueber eine Speicher-Suche finden =====
 * 1) warten, bis +0x28 kurz eine echte Hand zeigt (4 verschiedene Karten)
 * 2) GANZEN Speicher nach Zeigern auf diese 4 Karten-Statiken absuchen
 * 3) Fundstellen, an denen >=3 davon dicht beieinander liegen = Hand-Kandidat
 * 4) Kandidaten beobachten: echte Hand = immer 4 verschiedene, 1 Karte pro Zug
 * 5) fuer die besten: wer zeigt auf das Array? (Pfad vom Spieler-Objekt)      */
typedef struct { uintptr_t a; int p; } FHit;
typedef struct { uintptr_t start; int p, stride; int samples, good, changes, one; uint32_t last[4]; } FCand;

static int fc_read(const FCand *c, uint32_t ids[4]){
    for(int i=0;i<4;i++){
        uint64_t st; if(!read64(c->start+(uintptr_t)(i*c->stride),&st) || !is_ptr(st)) return 0;
        uint32_t id; if(!read32((uintptr_t)st+OFF_CARD_ID,&id) || !card_id_range(id)) return 0;
        ids[i]=id;
    }
    return 1;
}

static void handfind_cmd(int secs){
    if(secs<=0) secs=60;
    uintptr_t pl[2]={0,0}; int npl=find_both(pl);
    if(!npl){ printf("keine Spieler gefunden\n"); return; }
    uint64_t stat[2][4]; int have[2]={0,0};
    printf("warte auf einen Moment mit echter Hand (4 verschiedene Karten) ...\n"); fflush(stdout);
    g_int=0;
    int first_k=-1;
    for(int k=0;k<240 && !g_int && !(have[0] && (npl<2||have[1]));k++){
        if(first_k>=0 && k-first_k>=32) break;      /* einer gefunden: max. 8 s auf den zweiten warten */
        if(first_k<0 && (have[0]||have[1])) first_k=k;
        for(int p=0;p<npl;p++){
            if(have[p]) continue;
            uint64_t arr; if(!read64(pl[p]+OFF_HAND_ARR,&arr) || !is_ptr(arr)) continue;
            uint32_t ids[4]; int ok=1;
            for(int i=0;i<4 && ok;i++){
                if(!read64((uintptr_t)arr+(uintptr_t)i*CARD_STRIDE+OFF_REC_STATIC,&stat[p][i]) || !is_ptr(stat[p][i])) ok=0;
                else if(!read32((uintptr_t)stat[p][i]+OFF_CARD_ID,&ids[i]) || !card_id_range(ids[i])) ok=0;
            }
            if(ok && distinct4(ids)){
                have[p]=1;
                printf("  P%d Hand:",p);
                for(int i=0;i<4;i++){ const CardInfo *c=card_lookup(ids[i]); printf(" %s,",c?c->name:"?"); }
                printf("\n"); fflush(stdout);
            }
        }
        usleep(250000);
    }
    if(!have[0] && !have[1]){ printf("keine echte Hand gesehen -- im Replay, waehrend gespielt wird?\n"); return; }

    /* 2) Speicher nach den Statik-Zeigern absuchen */
    static FHit hits[20000]; int nh=0;
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    for(int i=0;i<g_nreg && nh<20000;i++){
        uintptr_t s0=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s0;a<e && nh<20000;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got && nh<20000;o+=8){
                uint64_t v; memcpy(&v,buf+o,8);
                for(int p=0;p<npl;p++) if(have[p]) for(int q=0;q<4;q++) if(v==stat[p][q]){ hits[nh].a=a+o; hits[nh].p=p; nh++; goto nexto; }
                nexto:;
            }
        }
    }
    free(buf);
    printf("%d Zeiger auf die Hand-Karten gefunden\n",nh);

    /* 3) Cluster: >=3 verschiedene Statiken innerhalb 0x100, gleicher Abstand */
    static FCand fc[1024]; int nfc=0;
    for(int i=0;i<nh && nfc<1024;i++){
        if(i>0 && hits[i-1].p==hits[i].p && hits[i].a-hits[i-1].a<0x100) continue;   /* nur Cluster-Anfang */
        int p=hits[i].p; uint64_t seen[4]; int ns=0; uintptr_t addrs[8]; int na=0;
        for(int j=i;j<nh && hits[j].a<hits[i].a+0x100 && na<8;j++){
            if(hits[j].p!=p) continue;
            uint64_t v; read64(hits[j].a,&v);
            int dup=0; for(int q=0;q<ns;q++) if(seen[q]==v) dup=1;
            if(!dup){ seen[ns++]=v; addrs[na++]=hits[j].a; }
        }
        if(ns<3) continue;
        int stride=(int)(addrs[1]-addrs[0]);
        for(int q=2;q<na;q++){ int d=(int)(addrs[q]-addrs[q-1]); if(d<stride) stride=d; }
        if(stride<8 || stride>0x80) continue;
        FCand c={0}; c.start=addrs[0]; c.p=p; c.stride=stride;
        uint32_t ids[4]; if(!fc_read(&c,ids)) continue;
        memcpy(c.last,ids,sizeof ids); fc[nfc++]=c;
    }
    printf("%d Hand-Kandidaten. Beobachte %d s -- Replay weiterlaufen lassen ...\n",nfc,secs); fflush(stdout);

    /* 4) beobachten */
    for(int k=0;k<secs*4 && !g_int;k++){
        for(int i=0;i<nfc;i++){
            FCand *c=&fc[i]; uint32_t ids[4]; c->samples++;
            if(!fc_read(c,ids) || !distinct4(ids)) continue;
            c->good++;
            if(memcmp(ids,c->last,sizeof ids)){
                int gone=0; for(int a=0;a<4;a++){ int f=0; for(int q=0;q<4;q++) if(c->last[a]==ids[q]) f=1; if(!f) gone++; }
                c->changes++; if(gone==1) c->one++;
                memcpy(c->last,ids,sizeof ids);
            }
        }
        usleep(250000);
    }
    for(int i=0;i<nfc;i++) for(int j=i+1;j<nfc;j++){
        long sa=(long)fc[i].one*100+(long)fc[i].good*100/(fc[i].samples?fc[i].samples:1);
        long sb=(long)fc[j].one*100+(long)fc[j].good*100/(fc[j].samples?fc[j].samples:1);
        if(sb>sa){ FCand t=fc[i]; fc[i]=fc[j]; fc[j]=t; }
    }
    printf("Beste Kandidaten:\n");
    int shown=0;
    for(int i=0;i<nfc && shown<8;i++){
        FCand *c=&fc[i];
        printf("  P%d  0x%lx  Stride 0x%X  gueltig %3d%%  Wechsel %d  davon 1er %d  jetzt:",
               c->p,(unsigned long)c->start,c->stride,c->good*100/(c->samples?c->samples:1),c->changes,c->one);
        for(int a=0;a<4;a++){ const CardInfo *ci=card_lookup(c->last[a]); if(ci) printf(" %s,",ci->name); else printf(" #%u,",c->last[a]); }
        printf("\n");
        /* 5) Pfad vom Spieler-Objekt zum Array (nur fuer echte Hand-Kandidaten) */
        /* echte Kandidaten (1er-Wechsel) -- oder, falls nichts gewechselt hat, die
           Stride-8-Arrays: so war die echte Hand beim ersten Fund aufgebaut */
        if(c->one>=2 || (c->stride==8 && shown<3)){
            long ch[8]; int cl=0, cp=-1;
            printf("      suche Pfad vom Spieler zum Array ...\n"); fflush(stdout);
            if(pathto_run(c->start,pl,npl,4,1,ch,&cl,&cp)){
                uintptr_t chk=chain_apply(pl[cp],ch,cl);
                printf("      Kontrolle: Kette ergibt 0x%lx (%s)\n",(unsigned long)chk,chk==c->start?"passt":"passt NICHT");
            } else printf("      kein Pfad in 4 Ebenen gefunden\n");
        }
        shown++;
    }
    if(!nfc) printf("  keine -- schick mir diese Ausgabe\n");
    { int anych=0; for(int i=0;i<nfc;i++) if(fc[i].changes) anych=1;
      if(nfc && !anych) printf("Hinweis: kein Kandidat hat gewechselt -- lief das Replay die ganze Zeit weiter (nicht pausiert/zu Ende)?\n"); }
}

/* ===== v45e: handscan -- Hand OHNE bekannte Offsets finden (nach einem Spiel-Update) =====
 * 1) alle 32-bit-Werte im Karten-ID-Bereich (26/27/28xxxxxx) einsammeln (Adresse + Wert, sortiert)
 * 2) Kandidaten, zwei Arten:
 *    P = 4 Zeiger (Stride 8/0x10/0x18/0x20) auf Objekte mit Karten-ID bei DEMSELBEN Feld +F
 *        (F = neues OFF_CARD_ID)
 *    I = 4 Karten-IDs direkt hintereinander (Stride 4/8/0x10/0x18/0x20)
 *    jeweils 4 verschiedene Karten. Keine feste Obergrenze mehr wie in v45d (2048 voll nach
 *    0.1 s mit statischen Karten-Listen -> die echte Hand kam nie in die Beobachtung).
 * 3) beobachten: pro Kandidat EIN Lese-Aufruf je Runde; echte Hand = bei jedem Zug wechselt
 *    genau EINE Karte. Statische Listen aendern sich nie und fallen raus.
 * 4) fuer die besten: wer zeigt auf das Array (bis 0x200 davor)? -> Weg zum Spieler-Objekt
 * Setzt keine Offsets, zeigt nur an. Im laufenden Match ausfuehren und dabei Karten spielen. */
#define HS_FMAX 0x100
#define HS_MAXC 400000
typedef struct { uintptr_t arr; uint32_t last[4]; uint16_t fo, good, changes, one; uint8_t stride, kind; } HSCand;
static uintptr_t *g_ida=NULL; static uint32_t *g_idv=NULL; static size_t g_nida=0, g_capida=0;
static int ida_add(uintptr_t a, uint32_t v){
    if(g_nida==g_capida){
        size_t nc=g_capida?g_capida*2:65536;
        if(nc>(size_t)8<<20) return 0;
        uintptr_t *q=realloc(g_ida,nc*sizeof *q); if(!q) return 0; g_ida=q;
        uint32_t *w=realloc(g_idv,nc*sizeof *w);  if(!w) return 0; g_idv=w;
        g_capida=nc;
    }
    g_ida[g_nida]=a; g_idv[g_nida]=v; g_nida++; return 1;
}
static size_t ida_lb(uintptr_t v){
    size_t lo=0, hi=g_nida;
    while(lo<hi){ size_t m=lo+(hi-lo)/2; if(g_ida[m]<v) lo=m+1; else hi=m; }
    return lo;
}
static HSCand *g_hs=NULL; static size_t g_nhs=0, g_caphs=0;
static int hs_add(const HSCand *c){
    if(g_nhs==g_caphs){
        size_t nc=g_caphs?g_caphs*2:16384; if(nc>HS_MAXC) nc=HS_MAXC;
        if(nc<=g_caphs) return 0;
        HSCand *q=realloc(g_hs,nc*sizeof *q); if(!q) return 0; g_hs=q; g_caphs=nc;
    }
    g_hs[g_nhs++]=*c; return 1;
}
/* liest die 4 Karten eines Kandidaten: 1 Lese-Aufruf fuer die 4 Eintraege, bei P dazu 4 ID-Reads */
static int hs_read(const HSCand *c, uint32_t ids[4]){
    unsigned char raw[0x80]; size_t need=(size_t)c->stride*3+(c->kind=='P'?8:4);
    if(rpm(c->arr,raw,need)!=(ssize_t)need) return 0;
    for(int i=0;i<4;i++){
        if(c->kind=='I'){ memcpy(&ids[i],raw+i*c->stride,4); if(!card_id_range(ids[i])) return 0; continue; }
        uint64_t p; memcpy(&p,raw+i*c->stride,8); if(!is_ptr(p)) return 0;
        if(!read32((uintptr_t)p+c->fo,&ids[i]) || !card_id_range(ids[i])) return 0;
    }
    return distinct4(ids);
}
static int hs_rawsame(const HSCand *c, unsigned char *prev){
    unsigned char raw[0x80]; size_t need=(size_t)c->stride*3+(c->kind=='P'?8:4);
    if(rpm(c->arr,raw,need)!=(ssize_t)need) return 1;
    int same=memcmp(raw,prev,need)==0; if(!same) memcpy(prev,raw,need);
    return same;
}
static void handscan_cmd(int secs){
    if(secs<=0) secs=40;
    unsigned char *buf=malloc(CHUNK); if(!buf) return;
    /* 1) Karten-IDs */
    fprintf(stderr,"handscan 1/4: Karten-IDs im Speicher suchen ...\n");
    long t0=mono_ms(); g_nida=0; int full=0;
    for(int i=0;i<g_nreg && !full;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && !full;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+4<=got;o+=4){ uint32_t v; memcpy(&v,buf+o,4);
                if(card_id_range(v) && !ida_add(a+o,v)){ full=1; break; } }
        }
    }
    fprintf(stderr,"  %zu Fundstellen%s (%.1f s)\n",g_nida,full?" (Obergrenze erreicht)":"",(mono_ms()-t0)/1000.0);
    if(!g_nida){ printf("keine Karten-IDs im Speicher -- im Match?\n"); free(buf); return; }
    /* 2a) Art I: 4 IDs direkt hintereinander */
    g_nhs=0; size_t nI=0, nP=0;
    static const int stI[5]={4,8,0x10,0x18,0x20};
    for(size_t k=0;k<g_nida;k++){
        for(int si=0;si<5;si++){
            uint32_t ids[4]; ids[0]=g_idv[k]; int ok=1;
            for(int q=1;q<4 && ok;q++){ size_t j=ida_lb(g_ida[k]+(uintptr_t)(q*stI[si]));
                if(j<g_nida && g_ida[j]==g_ida[k]+(uintptr_t)(q*stI[si])) ids[q]=g_idv[j]; else ok=0; }
            if(!ok || !distinct4(ids)) continue;
            HSCand c={0}; c.arr=g_ida[k]; c.kind='I'; c.stride=(uint8_t)stI[si]; memcpy(c.last,ids,sizeof ids);
            if(hs_add(&c)) nI++;
            break;
        }
    }
    /* 2b) Art P: Zeiger-Arrays */
    fprintf(stderr,"handscan 2/4: Zeiger-Arrays auf Karten-Objekte suchen ...\n"); t0=mono_ms();
    static const int stP[4]={8,0x10,0x18,0x20};
    int capped=0;
    for(int i=0;i<g_nreg && !capped;i++){
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e && !capped;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+8<=got && !capped;o+=8){
                uint64_t p0; memcpy(&p0,buf+o,8);
                if(!is_ptr(p0)) continue;
                size_t k=ida_lb((uintptr_t)p0);
                for(int hit=0;k<g_nida && g_ida[k]<(uintptr_t)p0+HS_FMAX && !hit;k++){
                    int fo=(int)(g_ida[k]-(uintptr_t)p0);
                    for(int si=0;si<4 && !hit;si++){
                        int st=stP[si];
                        if(o+3*st+8>got) continue;
                        uint32_t ids[4]; int ok=1;
                        for(int q=0;q<4 && ok;q++){
                            uint64_t pq; memcpy(&pq,buf+o+q*st,8);
                            if(!is_ptr(pq) || !read32((uintptr_t)pq+(uintptr_t)fo,&ids[q]) || !card_id_range(ids[q])) ok=0;
                        }
                        if(!ok || !distinct4(ids)) continue;
                        HSCand c={0}; c.arr=a+o; c.kind='P'; c.stride=(uint8_t)st; c.fo=(uint16_t)fo; memcpy(c.last,ids,sizeof ids);
                        if(hs_add(&c)) nP++; else capped=1;
                        hit=1;
                    }
                }
            }
        }
    }
    fprintf(stderr,"  Kandidaten: %zu Zeiger-Arrays (P), %zu ID-Reihen (I)%s (%.1f s)\n",nP,nI,
            capped?" -- Obergrenze erreicht":"",(mono_ms()-t0)/1000.0);
    if(!g_nhs){ printf("keine Kandidaten mit 4 verschiedenen Karten gefunden\n"); free(buf); return; }
    /* 3) beobachten: Rohdaten vergleichen (1 Aufruf), nur bei Aenderung Karten aufloesen */
    unsigned char (*prev)[0x80]=calloc(g_nhs,0x80);
    if(!prev){ printf("zu wenig Speicher fuer %zu Kandidaten\n",g_nhs); free(buf); return; }
    for(size_t i=0;i<g_nhs;i++) hs_rawsame(&g_hs[i],prev[i]);
    printf("handscan 3/4: beobachte %zu Kandidaten %d s -- jetzt Karten SPIELEN ...\n",g_nhs,secs);
    g_int=0; long tend=mono_ms()+secs*1000L; int rounds=0; long tround=0;
    while(!g_int && mono_ms()<tend){
        long r0=mono_ms();
        for(size_t i=0;i<g_nhs;i++){
            HSCand *c=&g_hs[i];
            if(hs_rawsame(c,prev[i])) continue;
            uint32_t ids[4]; if(!hs_read(c,ids)) continue;
            if(c->good<65535) c->good++;
            if(memcmp(ids,c->last,sizeof ids)){
                int gone=0; for(int a2=0;a2<4;a2++){ int f=0; for(int q=0;q<4;q++) if(c->last[a2]==ids[q]) f=1; if(!f) gone++; }
                if(c->changes<65535) c->changes++;
                if(gone==1 && c->one<65535) c->one++;
                memcpy(c->last,ids,sizeof ids);
            }
        }
        rounds++; tround=mono_ms()-r0;
        if(tround<250) usleep((useconds_t)(250-tround)*1000);
    }
    g_int=0; free(prev);
    fprintf(stderr,"  %d Runden, letzte Runde %ld ms\n",rounds,tround);
    size_t nch=0; for(size_t i=0;i<g_nhs;i++) if(g_hs[i].changes) nch++;
    printf("Kandidaten mit Kartenwechsel: %zu von %zu\n",nch,g_nhs);
    /* Top 12 nach 1er-Wechseln (Teil-Auswahl, kein volles Sortieren) */
    int top[12]; int nt=0;
    for(size_t i=0;i<g_nhs;i++){
        if(!g_hs[i].changes) continue;
        int pos=nt; while(pos>0 && g_hs[top[pos-1]].one < g_hs[i].one) pos--;
        if(pos>=12) continue;
        if(nt<12) nt++;
        for(int q=nt-1;q>pos;q--) top[q]=top[q-1];
        top[pos]=(int)i;
    }
    printf("Beste Kandidaten (echte Hand: viele 1er-Wechsel, etwa so viele wie gespielte Karten):\n");
    for(int t=0;t<nt;t++){
        HSCand *c=&g_hs[top[t]];
        printf("  %c 0x%lx  Stride 0x%X  ",c->kind,(unsigned long)c->arr,c->stride);
        if(c->kind=='P') printf("Karten-ID-Feld +0x%X  ",c->fo); else printf("IDs direkt  ");
        printf("Wechsel %u  davon 1er %u  jetzt:",c->changes,c->one);
        for(int a2=0;a2<4;a2++){ const CardInfo *ci=card_lookup(c->last[a2]); if(ci) printf(" %s,",ci->name); else printf(" #%u,",c->last[a2]); }
        printf("\n");
    }
    if(!nt){ printf("  keiner hat gewechselt -- wurden waehrend der Beobachtung Karten gespielt?\n"); free(buf); return; }
    /* 4) Rueck-Referenzen fuer die besten 3 */
    printf("handscan 4/4: wer zeigt auf das Hand-Array (Zeiger bis 0x200 davor)?\n");
    int done=0;
    for(int t=0;t<nt && done<3;t++){
        HSCand *c=&g_hs[top[t]]; if(c->one<2) continue; done++;
        printf("  Array 0x%lx:\n",(unsigned long)c->arr);
        int nr=0;
        for(int r=0;r<g_nreg && nr<12;r++){
            uintptr_t s=g_reg[r].start,e=g_reg[r].end;
            for(uintptr_t a=s;a<e && nr<12;a+=CHUNK){
                size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
                ssize_t got=rpm(a,buf,len); if(got<=0) continue;
                for(ssize_t o=0;o+8<=got && nr<12;o+=8){
                    uint64_t v; memcpy(&v,buf+o,8);
                    if(v>c->arr || c->arr-v>0x200) continue;
                    uint64_t vt=0; read64((uintptr_t)v,&vt);
                    printf("    @0x%lx -> Array-0x%lx   (Objekt dort: +0 = %#lx%s)\n",(unsigned long)(a+o),
                           (unsigned long)(c->arr-v),(unsigned long)(rel_libg(vt)?rel_libg(vt):vt),rel_libg(vt)?" libg-rel":"");
                    nr++;
                }
            }
        }
        if(!nr) printf("    keine\n");
    }
    if(!done) printf("  kein Kandidat mit mindestens 2 Ein-Karten-Wechseln\n");
    free(buf);
}

static void players_cmd(void){
    uintptr_t p[2]={0,0}; int n=find_both(p);
    printf("Player-Objekte: %d\n",n);
    for(int i=0;i<n;i++){
        uint32_t el=0, ids[4]; read32(p[i],&el);
        int own=valid_hand(p[i],ids);
        printf("  [%d] 0x%lx  Elixir=%u  %s\n",i,(unsigned long)p[i],el,own?"<- Hand lesbar":"<- Hand nicht lesbar (Gegner im Live-Match)");
    }
}

typedef struct { uintptr_t base; uint32_t hp, mh; } Ent;
static unsigned char g_hot[MAXREG];

static int scan_ents_into(Ent *out, int max, int only_hot, int mark_hot){
    unsigned char *buf=malloc(CHUNK); if(!buf) return 0;
    int n=0;
    if(mark_hot) memset(g_hot,0,sizeof g_hot);
    for(int i=0;i<g_nreg;i++){
        if(only_hot && !g_hot[i]) continue;
        uintptr_t s=g_reg[i].start,e=g_reg[i].end;
        for(uintptr_t a=s;a<e;a+=CHUNK){
            size_t len=(e-a)<CHUNK?(size_t)(e-a):CHUNK;
            ssize_t got=rpm(a,buf,len); if(got<=0) continue;
            for(ssize_t o=0;o+0x18<=got;o+=4){
                uint32_t hp,d8,c,mh,mh2;
                memcpy(&hp,buf+o,4); memcpy(&d8,buf+o+8,4); memcpy(&c,buf+o+0x0C,4);
                memcpy(&mh,buf+o+0x10,4); memcpy(&mh2,buf+o+0x14,4);
                if(d8==0&&c==100&&mh==mh2&&mh>100&&mh<=200000&&hp>0&&hp<=mh){
                    if(n<max){ out[n].base=a+o; out[n].hp=hp; out[n].mh=mh; n++; }
                    if(mark_hot) g_hot[i]=1;
                }
            }
        }
    }
    free(buf); return n;
}

#define MAXT  96
#define TOBJ  10
#define TSLOT 128          /* 0x200 / 4 */
typedef struct {
    uintptr_t base; int used, missed, nobj, init;
    uint32_t mh;
    uintptr_t obj[TOBJ]; int objoff[TOBJ];   /* objoff: Offset des Zeigers in der Entity, -1 = Entity selbst */
    float prev[TOBJ][TSLOT];
    signed char dir[TOBJ][TSLOT];
    unsigned char streak[TOBJ][TSLOT];
    int locked; uintptr_t lcomp; int loff; float last; int d;
    uint64_t c70, cf0; char name[24];
    uint32_t cid; char cname[40]; int cuid;
    int32_t tpy; int tpd, tpn;          /* v46h: letzte y (Spiel-Einheiten), Laufrichtung daraus */
} Track;
static Track g_tr[MAXT];
/* gelernte Positions-Layouts: Zeiger bei Entity+objoff (-1 = Entity selbst) -> Komponente
   mit Klasse cls (libg-Pointer bei +0) -> Laufkoordinate bei +foff                     */
typedef struct { int objoff, foff; uint64_t cls; } PosLay;
static PosLay g_lay[32]; static int g_nlay=0;
static void learn_layout(int objoff, int foff, uintptr_t comp){
    uint64_t cls; if(!read64(comp,&cls) || !rel_libg(cls)) return;   /* nur echte Klassen-Zeiger */
    for(int i=0;i<g_nlay;i++) if(g_lay[i].objoff==objoff && g_lay[i].foff==foff && g_lay[i].cls==cls) return;
    if(g_nlay<32){ g_lay[g_nlay].objoff=objoff; g_lay[g_nlay].foff=foff; g_lay[g_nlay].cls=cls; g_nlay++;
        fprintf(stderr,"[pos] Layout gelernt: Entity%s0x%X -> Klasse libg+%#lx Feld +0x%X\n",
                objoff<0?"":"+",objoff<0?0:objoff,(unsigned long)rel_libg(cls),foff); }
}
/* v46f: Kandidaten fuer ein Positions-Layout. Ein Feld gilt erst als Position, wenn es bei mindestens 2
   Einheiten STEIGT und bei mindestens 2 anderen FAELLT (beide Teams laufen gegeneinander). Zeitgeber,
   Lebensdauer, Animationen laufen bei allen Einheiten in dieselbe Richtung -> werden nie bestaetigt. */
typedef struct { int objoff, foff; uint64_t cls; uintptr_t up[4], dn[4]; int nup, ndn; } PosCand;
static PosCand g_pcand[64]; static int g_npcand=0;
static int poscand_vote(int objoff, int foff, uintptr_t comp, int dr, uintptr_t unit){
    uint64_t cls; if(!read64(comp,&cls) || !rel_libg(cls)) return 0;
    PosCand *c=NULL;
    for(int i=0;i<g_npcand;i++) if(g_pcand[i].objoff==objoff && g_pcand[i].foff==foff && g_pcand[i].cls==cls) c=&g_pcand[i];
    if(!c){ if(g_npcand>=64) return 0; c=&g_pcand[g_npcand++]; memset(c,0,sizeof *c);
            c->objoff=objoff; c->foff=foff; c->cls=cls; }
    uintptr_t *arr = dr>0 ? c->up : c->dn; int *n = dr>0 ? &c->nup : &c->ndn;
    int seen=0; for(int i=0;i<*n;i++) if(arr[i]==unit) seen=1;
    if(!seen && *n<4) arr[(*n)++]=unit;
    return c->nup>=2 && c->ndn>=2;
}
static void track_clear_uid(int uid){
    for(int i=0;i<MAXT;i++) if(g_tr[i].used && g_tr[i].cuid==uid){ g_tr[i].cid=0; g_tr[i].cname[0]=0; g_tr[i].cuid=0; }
}

/* ===== Karten-Identitaet einer Einheit direkt aus dem Speicher =====
 * Die Einheit zeigt (ueber 1-2 Pointer) auf ihre Daten: entweder ein Objekt mit
 * Karten-ID (26/27/28xxxxxx, wie card static +0x40) oder einen Namens-String
 * ("Knight", "MiniPekka" ...). Der Pfad ist pro Build unbekannt -> wird gesucht
 * und als Muster gecacht. Ergebnis ist eine Heuristik, mit `cardof` pruefen.  */
static void norm_name(const char *s, char *o, size_t n){
    size_t k=0; for(;*s && k+1<n;s++){ unsigned char c=(unsigned char)*s;
        if(isalnum(c)) o[k++]=(char)tolower(c); } o[k]=0;
}
/* Namens-String -> Karten-ID (exakt oder Singular/Plural), 0 = keine */
static uint32_t card_by_name(const char *s){
    char a[48],b[48]; norm_name(s,a,sizeof a); size_t la=strlen(a);
    if(la<3) return 0;
    uint32_t plural=0;
    for(size_t i=0;i<sizeof CARDS/sizeof CARDS[0];i++){
        norm_name(CARDS[i].name,b,sizeof b); size_t lb=strlen(b);
        if(strcmp(a,b)==0) return CARDS[i].id;
        if(!plural && lb==la+1 && b[la]=='s' && strncmp(a,b,la)==0) plural=CARDS[i].id;
    }
    return plural;
}
/* liest einen C-String bei p: >=3 Zeichen, Grossbuchstabe vorn, NUL-terminiert */
static int read_cstr(uintptr_t p, char *out, size_t n){
    unsigned char b[40]; if(rpm(p,b,sizeof b)!=(ssize_t)sizeof b) return 0;
    if(!isupper(b[0])) return 0;
    size_t k=0; while(k<sizeof b && k+1<n && (isalnum(b[k])||b[k]=='_'||b[k]==' '||b[k]=='.')) k++;
    if(k<3 || k>=sizeof b || b[k]!=0) return 0;
    memcpy(out,b,k); out[k]=0; return 1;
}
/* Muster: Pointer-Kette o[0..nhop-1], dann Feld fo: kind 'I'=u32 ID, 'S'=char* , 'T'=inline String */
typedef struct { int nhop; int o[2]; int fo; char kind; int hits;
                 int uid; int ns; uint32_t sid[32]; uint32_t smh[32]; } CPat;
/* verworfene Muster (liefern fuer verschiedene Einheiten immer dieselbe ID) */
typedef struct { int nhop, o0, o1, fo; char kind; } CBad;
static CBad g_cbad[16]; static int g_ncbad=0; static int g_cuid=0;
static int is_bad(int nhop,int o0,int o1,int fo,char kind){
    for(int i=0;i<g_ncbad;i++){ CBad *b=&g_cbad[i];
        if(b->nhop==nhop && b->o0==o0 && b->o1==o1 && b->fo==fo && b->kind==kind) return 1; }
    return 0;
}
#define NCPAT 8
static CPat g_cpat[NCPAT]; static int g_ncpat=0;
static uintptr_t g_plobj[2]={0,0};   /* Player-Objekte nie als Kartenquelle */
#define NNEG 64
static uint64_t g_neg[NNEG]; static int g_nneg=0;  /* Klassen ohne Treffer */
/* Player-Objekte samt umschliessendem Objekt (Elixir-Block sitzt bei +0x1e0) nie
   als Kartenquelle -- sonst liefert der Besitzer fuer JEDE Einheit dieselbe ID */
static int skip_obj(uint64_t v){
    for(int i=0;i<2;i++){ uint64_t p=g_plobj[i];
        if(p && v+0x400>=p && v<=p+0x400) return 1; }
    return 0;
}

/* prueft ein Objekt bei a auf Treffer; gibt ID zurueck (0 = nichts), fo/kind/name gesetzt */
static uint32_t probe_obj(uintptr_t a, int *fo, char *kind, char *nm, size_t nn){
    unsigned char b[0x200]; if(rpm(a,b,sizeof b)!=(ssize_t)sizeof b) return 0;
    for(int o=0;o+4<=(int)sizeof b;o+=4){
        uint32_t v; memcpy(&v,b+o,4);
        if(card_id_range(v)){
            const CardInfo *c=card_lookup(v);
            *fo=o; *kind='I'; if(c) snprintf(nm,nn,"%s",c->name); else snprintf(nm,nn,"#%u",v);
            return v; }
    }
    for(int o=0;o+8<=(int)sizeof b;o+=8){
        uint64_t v; memcpy(&v,b+o,8);
        char s[40];
        if(is_ptr(v) && read_cstr((uintptr_t)v,s,sizeof s)){
            uint32_t id=card_by_name(s);
            if(id){ *fo=o; *kind='S'; snprintf(nm,nn,"%s",s); return id; }
        }
    }
    return 0;
}
static uint32_t apply_cpat(const CPat *p, uintptr_t base, char *nm, size_t nn){
    uintptr_t a=base;
    for(int h=0;h<p->nhop;h++){ uint64_t v; if(!read64(a+p->o[h],&v) || !is_ptr(v)) return 0; a=(uintptr_t)v; }
    if(p->kind=='I'){ uint32_t v; if(!read32(a+p->fo,&v)) return 0;
        if(!card_id_range(v)) return 0;
        const CardInfo *c=card_lookup(v); if(c) snprintf(nm,nn,"%s",c->name); else snprintf(nm,nn,"#%u",v);
        return v; }
    uint64_t v; char s[40]; if(!read64(a+p->fo,&v) || !is_ptr(v) || !read_cstr((uintptr_t)v,s,sizeof s)) return 0;
    snprintf(nm,nn,"%s",s); return card_by_name(s);
}
/* Breitensuche bis Tiefe 2; verbose=1 druckt alle Treffer (fuer `cardof`) */
static uint32_t card_search(uintptr_t base, int verbose, CPat *found, char *nm, size_t nn){
    uint32_t best=0; int fo; char kind;
    uint32_t id=probe_obj(base,&fo,&kind,nm,nn);
    if(id && is_bad(0,0,0,fo,kind)) id=0;
    if(id){ CPat p={0}; p.fo=fo; p.kind=kind; if(found) *found=p;
        if(verbose) printf("  Tiefe 0: +0x%X %c -> %u %s\n",fo,kind,id,nm);
        if(!verbose) return id;
        best=id; }
    unsigned char b0[0x200]; if(rpm(base,b0,sizeof b0)!=(ssize_t)sizeof b0) return best;
    for(int o1=0;o1+8<=(int)sizeof b0;o1+=8){
        uint64_t p1; memcpy(&p1,b0+o1,8); if(!is_ptr(p1) || skip_obj(p1)) continue;
        char n1[40]; id=probe_obj((uintptr_t)p1,&fo,&kind,n1,sizeof n1);
        if(id && is_bad(1,o1,0,fo,kind)) id=0;
        if(id){ if(verbose) printf("  Tiefe 1: [+0x%X] +0x%X %c -> %u %s\n",o1,fo,kind,id,n1);
            if(!best){ best=id; snprintf(nm,nn,"%s",n1); if(found){ CPat p={0}; p.nhop=1; p.o[0]=o1; p.fo=fo; p.kind=kind; *found=p; } }
            if(!verbose) return best; }
    }
    if(best && !verbose) return best;
    for(int o1=0;o1+8<=(int)sizeof b0;o1+=8){
        uint64_t p1; memcpy(&p1,b0+o1,8); if(!is_ptr(p1) || skip_obj(p1)) continue;
        unsigned char b1[0x200]; if(rpm((uintptr_t)p1,b1,sizeof b1)!=(ssize_t)sizeof b1) continue;
        for(int o2=0;o2+8<=(int)sizeof b1;o2+=8){
            uint64_t p2; memcpy(&p2,b1+o2,8); if(!is_ptr(p2) || p2==(uint64_t)base || skip_obj(p2)) continue;
            char n2[40]; id=probe_obj((uintptr_t)p2,&fo,&kind,n2,sizeof n2);
            if(id && is_bad(2,o1,o2,fo,kind)) id=0;
            if(id){ if(verbose) printf("  Tiefe 2: [+0x%X][+0x%X] +0x%X %c -> %u %s\n",o1,o2,fo,kind,id,n2);
                if(!best){ best=id; snprintf(nm,nn,"%s",n2); if(found){ CPat p={0}; p.nhop=2; p.o[0]=o1; p.o[1]=o2; p.fo=fo; p.kind=kind; *found=p; } }
                if(!verbose) return best; }
        }
    }
    return best;
}
/* fuer collect: erst gelernte Muster (meist bestaetigte zuerst), sonst suchen + merken */
/* Konsistenz: ein echtes Einheit->Karte-Muster liefert fuer verschiedene Einheiten
 * (verschiedene maxHP) verschiedene IDs. Gleiche ID fuer >=4 verschiedene maxHP
 * = Feld gehoert dem Besitzer/Deck, nicht der Einheit -> Muster verwerfen.      */
static void track_clear_uid(int uid);
static int cpat_check(CPat *p, uint32_t id, uint32_t mh){
    if(p->ns<32){ p->sid[p->ns]=id; p->smh[p->ns]=mh; p->ns++; }
    uint32_t mhs[32]; int nm=0;
    for(int k=0;k<p->ns;k++){ if(p->sid[k]!=id) continue;
        int dup=0; for(int q=0;q<nm;q++) if(mhs[q]==p->smh[k]) dup=1;
        if(!dup) mhs[nm++]=p->smh[k]; }
    return nm>=4;                     /* 1 = schlecht */
}
static void cpat_drop(int i){
    CPat *p=&g_cpat[i];
    if(g_ncbad<16){ CBad b={p->nhop,p->o[0],p->o[1],p->fo,p->kind}; g_cbad[g_ncbad++]=b; }
    fprintf(stderr,"[karte] Muster verworfen (gleiche ID fuer viele Einheiten): Tiefe %d [+0x%X][+0x%X] Feld +0x%X\n",
            p->nhop,p->o[0],p->o[1],p->fo);
    track_clear_uid(p->uid);
    for(int k=i;k<g_ncpat-1;k++) g_cpat[k]=g_cpat[k+1];
    g_ncpat--;
}
static int g_last_uid=0;   /* uid des Musters, das die letzte ID geliefert hat */
static uint32_t entity_card(uintptr_t base, uint64_t cls, uint32_t mh, char *nm, size_t nn){
    nm[0]=0; g_last_uid=0;
    for(int i=0;i<g_ncpat;i++){
        uint32_t id=apply_cpat(&g_cpat[i],base,nm,nn);
        if(!id) continue;
        if(cpat_check(&g_cpat[i],id,mh)){ cpat_drop(i); i--; nm[0]=0; continue; }
        g_cpat[i].hits++; g_last_uid=g_cpat[i].uid;
        while(i>0 && g_cpat[i].hits>g_cpat[i-1].hits){ CPat t=g_cpat[i]; g_cpat[i]=g_cpat[i-1]; g_cpat[i-1]=t; i--; }
        return id;
    }
    if(cls) for(int i=0;i<g_nneg;i++) if(g_neg[i]==cls) return 0;
    CPat p; uint32_t id=card_search(base,0,&p,nm,nn);
    if(!id && cls && g_nneg<NNEG) g_neg[g_nneg++]=cls;
    if(id && g_ncpat<NCPAT){
        p.hits=1; p.uid=++g_cuid; p.ns=0; cpat_check(&p,id,mh);
        g_cpat[g_ncpat++]=p; g_last_uid=p.uid;
        fprintf(stderr,"[karte] neues Muster: Tiefe %d [+0x%X][+0x%X] Feld +0x%X (%c) -> %u %s\n",
                p.nhop,p.o[0],p.o[1],p.fo,p.kind,id,nm);
    }
    return id;
}
/* ===== v46b: unitpath <base> <karten-id> -- alle Zeiger-Wege (bis Tiefe 3) von einer Einheit zu
 * ihrer BEKANNTEN Karte: als Karten-ID (u32) oder als Namens-String. Fuer 2-3 Einheiten verschiedener
 * Karten ausfuehren; der Weg, der bei allen vorkommt, ist der echte (cardof nimmt nur den ersten Treffer
 * bis Tiefe 2 und lieferte Zufallstreffer). Zeigt nur an, setzt nichts. */
#define UP_MAXN 300000
/* alle LESBAREN Regionen (auch r--p, Datei-Mappings): Karten-Daten liegen evtl. nicht in rw-p */
static Region *g_rall=NULL; static int g_nrall=0;
static void load_regions_all(void){
    if(!g_rall) g_rall=malloc(sizeof(Region)*MAXREG);
    g_nrall=0; if(!g_rall) return;
    char path[64]; snprintf(path,sizeof path,"/proc/%d/maps",g_pid);
    FILE *f=fopen(path,"r"); if(!f) return;
    char line[512];
    while(fgets(line,sizeof line,f) && g_nrall<MAXREG){
        unsigned long a,e; char perms[8]={0}; char rest[400]={0};
        int nf=sscanf(line,"%lx-%lx %7s %*s %*s %*s %399[^\n]",&a,&e,perms,rest);
        if(nf<3 || perms[0]!='r') continue;
        if(nf>=4 && strncmp(rest,"/dev/",5)==0) continue;
        g_rall[g_nrall].start=a; g_rall[g_nrall].end=e; g_nrall++;
    }
    fclose(f);
}
static int is_ptr_any(uint64_t v){
    if(g_nrall<=0 || v<g_rall[0].start || v>=g_rall[g_nrall-1].end) return 0;
    int lo=0, hi=g_nrall-1;
    while(lo<=hi){ int m=lo+(hi-lo)/2;
        if(v<g_rall[m].start) hi=m-1; else if(v>=g_rall[m].end) lo=m+1; else return 1; }
    return 0;
}
#define UP_HASH (1u<<20)
typedef struct { uintptr_t a; int parent; int off; int depth; } UPNode;
static UPNode *g_up=NULL; static uintptr_t *g_uph=NULL;
static int up_seen(uintptr_t a){
    uint32_t h=(uint32_t)((a>>3)*2654435761u)&(UP_HASH-1);
    while(g_uph[h]){ if(g_uph[h]==a) return 1; h=(h+1)&(UP_HASH-1); }
    g_uph[h]=a; return 0;
}
static void up_print(int idx, int foff, char kind, uint32_t id, const char *s){
    int chain[8], n=0; for(int x=idx; x>0 && n<8; x=g_up[x].parent) chain[n++]=g_up[x].off;
    printf("  Tiefe %d:",n);
    for(int k=n-1;k>=0;k--) printf(" [+0x%X]",chain[k]);
    if(kind=='I'){ const CardInfo *c=card_lookup(id); printf(" +0x%X I -> %u %s\n",foff,id,c?c->name:""); }
    else printf(" +0x%X S -> \"%s\"\n",foff,s);
}
static void unitpath_cmd(uintptr_t base, uint32_t want){
    const CardInfo *ci=want?card_lookup(want):NULL;
    if(want) printf("Wege von 0x%lx zu %u %s (Tiefe <=3):\n",(unsigned long)base,want,ci?ci->name:"?");
    else     printf("Wege von 0x%lx zu IRGENDEINER Karten-ID / Kartennamen (Tiefe <=3):\n",(unsigned long)base);
    if(!g_up) g_up=malloc(sizeof(UPNode)*UP_MAXN);
    if(!g_uph) g_uph=malloc(sizeof(uintptr_t)*UP_HASH);
    if(!g_up || !g_uph){ printf("kein Speicher\n"); return; }
    memset(g_uph,0,sizeof(uintptr_t)*UP_HASH);
    load_regions(); load_regions_all();     /* aktuelle Speicherkarte (Match-Regionen sind evtl. neu) */
    int n=0, head=0, hits=0;
    g_up[n].a=base; g_up[n].parent=-1; g_up[n].off=0; g_up[n].depth=0; n++; up_seen(base);
    while(head<n && hits<80){
        UPNode nd=g_up[head]; int idx=head++;
        unsigned char b[0x200]; if(rpm(nd.a,b,sizeof b)!=(ssize_t)sizeof b) continue;
        for(int o=0;o+4<=(int)sizeof b && hits<80;o+=4){
            uint32_t v; memcpy(&v,b+o,4);
            if(nd.depth>0 && (want ? v==want : card_id_range(v))){ up_print(idx,o,'I',v,NULL); hits++; }
        }
        for(int o=0;o+8<=(int)sizeof b;o+=8){
            uint64_t v; memcpy(&v,b+o,8);
            if(!is_ptr_any(v)) continue;
            char str[40];
            if(nd.depth>0 && hits<80 && read_cstr((uintptr_t)v,str,sizeof str)
               && (want ? card_by_name(str)==want : card_by_name(str)!=0)){
                up_print(idx,o,'S',0,str); hits++; }
            if(nd.depth<3 && n<UP_MAXN && !up_seen((uintptr_t)v) && !skip_obj(v)){
                g_up[n].a=(uintptr_t)v; g_up[n].parent=idx; g_up[n].off=o; g_up[n].depth=nd.depth+1; n++;
            }
        }
    }
    printf("(%d Objekte durchsucht, %d Treffer%s; Regionen rw %d, lesbar %d)\n",head,hits,
           hits>=80?", bei 80 abgeschnitten":"",g_nreg,g_nrall);
}

/* ===== v46g: posscan <base> -- Positionsfeld finden, wenn findpos nichts meldet. Beobachtet das Fenster
 * Base-0x800..Base+0x800 (die HP-Signatur sitzt evtl. MITTEN im Einheiten-Objekt) und bis zu 32 Objekte,
 * auf die dieses Fenster zeigt. Meldet jedes 4-Byte-Feld, das 6x in Folge in dieselbe Richtung laeuft,
 * getrennt als Float UND als Ganzzahl (Position kann nach dem Update ein int sein). Nur Anzeige. */
#define PS_WIN 0x1000
#define PS_OBJ 33
static void posscan_cmd(uintptr_t base, int secs){
    if(secs<=0) secs=10;
    static unsigned char cur[PS_OBJ][PS_WIN], prev[PS_OBJ][PS_WIN];
    static signed char fdir[PS_OBJ][PS_WIN/4], idir[PS_OBJ][PS_WIN/4];
    static unsigned char fst[PS_OBJ][PS_WIN/4], ist[PS_OBJ][PS_WIN/4], done[PS_OBJ][PS_WIN/4];
    uintptr_t obj[PS_OBJ]; int olen[PS_OBJ], ooff[PS_OBJ], n=0;
    obj[0]=base-0x800; olen[0]=PS_WIN; ooff[0]=0; n=1;
    if(rpm(obj[0],prev[0],PS_WIN)!=PS_WIN){ printf("Fenster um 0x%lx unlesbar\n",(unsigned long)base); return; }
    for(int o=0;o+8<=PS_WIN && n<PS_OBJ;o+=8){
        uint64_t v; memcpy(&v,prev[0]+o,8);
        if(!is_ptr_any(v) || (v>=obj[0] && v<obj[0]+PS_WIN)) continue;
        int dup=0; for(int k=1;k<n;k++) if(obj[k]==(uintptr_t)v) dup=1;
        if(dup) continue;
        if(rpm((uintptr_t)v,prev[n],0x200)!=0x200) continue;
        obj[n]=(uintptr_t)v; olen[n]=0x200; ooff[n]=o-0x800; n++;
    }
    memset(fdir,0,sizeof fdir); memset(idir,0,sizeof idir); memset(fst,0,sizeof fst); memset(ist,0,sizeof ist); memset(done,0,sizeof done);
    printf("posscan 0x%lx: Fenster -0x800..+0x800 + %d Objekte, %d s -- Einheit LAUFEN lassen\n",(unsigned long)base,n-1,secs);
    fflush(stdout); g_int=0; int hits=0;
    for(int tick=0; tick<secs*5 && !g_int && hits<60; tick++){
        usleep(200000);
        for(int k=0;k<n;k++){
            if(rpm(obj[k],cur[k],olen[k])!=olen[k]) continue;
            for(int s4=0;s4<olen[k]/4;s4++){
                if(k==0 && s4*4>=0x800 && s4*4<0x818) continue;          /* HP-Signatur selbst */
                int32_t a,b; float fa,fb;
                memcpy(&a,prev[k]+s4*4,4); memcpy(&b,cur[k]+s4*4,4);
                if(a==b) continue;
                memcpy(&fa,&a,4); memcpy(&fb,&b,4);
                /* Float-Sicht */
                if(isfinite(fa) && isfinite(fb) && fabsf(fb)>=0.5f && fabsf(fb)<=5000.0f && fabsf(fb-fa)>=0.005f && fabsf(fb-fa)<50.0f){
                    signed char d=fb>fa?1:-1;
                    if(fdir[k][s4]==d){ if(fst[k][s4]<200) fst[k][s4]++; } else { fdir[k][s4]=d; fst[k][s4]=1; }
                } else fst[k][s4]=0;
                /* Ganzzahl-Sicht */
                long di=(long)b-(long)a;
                if(labs(di)>=1 && labs(di)<=200000 && labs((long)b)<=50000000L){
                    signed char d=di>0?1:-1;
                    if(idir[k][s4]==d){ if(ist[k][s4]<200) ist[k][s4]++; } else { idir[k][s4]=d; ist[k][s4]=1; }
                } else ist[k][s4]=0;
                int fh = fst[k][s4]==6, ih = ist[k][s4]==6;
                if((fh || ih) && !(done[k][s4] & (fh?1:2))){
                    done[k][s4] |= fh?1:2; hits++;
                    if(k==0) printf("  Base%s0x%X", s4*4-0x800<0?"-":"+", (unsigned)abs(s4*4-0x800));
                    else     printf("  [Base%s0x%X]+0x%X", ooff[k]<0?"-":"+", (unsigned)abs(ooff[k]), s4*4);
                    if(fh) printf("  FLOAT %g -> %g  %s\n",fa,fb,fb>fa?"steigt":"faellt");
                    else   printf("  INT   %d -> %d  %s\n",a,b,b>a?"steigt":"faellt");
                }
            }
            memcpy(prev[k],cur[k],olen[k]);
        }
    }
    g_int=0;
    printf("(posscan fertig, %d Meldungen)\n",hits);
}

static void cardof_cmd(uintptr_t base){
    printf("Karten-Suche ab 0x%lx (Tiefe <=2):\n",(unsigned long)base);
    char nm[40]; uint32_t id=card_search(base,1,NULL,nm,sizeof nm);
    if(!id) printf("  nichts gefunden -- weder Karten-ID noch Kartenname in 2 Pointer-Schritten\n");
    else    printf("  => erster Treffer: %u %s\n",id,nm);
}

static void try_layouts(Track *t){
    for(int L=0; L<g_nlay && !t->locked; L++){
        uintptr_t comp=t->base;
        if(g_lay[L].objoff>=0){ uint64_t v; if(!read64(t->base+(uintptr_t)g_lay[L].objoff,&v) || !is_ptr(v)) continue; comp=(uintptr_t)v; }
        uint64_t cls; if(!read64(comp,&cls) || cls!=g_lay[L].cls) continue;
        uint32_t r; float f; if(!read32(comp+(uintptr_t)g_lay[L].foff,&r)) continue; memcpy(&f,&r,4);
        if(!isfinite(f) || fabsf(f)<1.5f || f<-5.0f || f>400.0f) continue;   /* v46e: wie beim Lernen */
        t->locked=1; t->lcomp=comp; t->loff=g_lay[L].foff; t->last=f; t->d=0;
    }
}
static void track_init(Track *t, uintptr_t base, uint32_t mh){
    memset(t,0,sizeof *t);
    t->used=1; t->base=base; t->mh=mh;
    unsigned char hdr[0x200];
    if(rpm(base,hdr,sizeof hdr)!=(ssize_t)sizeof hdr){ t->nobj=1; t->obj[0]=base; t->objoff[0]=-1; return; }
    t->objoff[t->nobj]=-1; t->obj[t->nobj++]=base;
    for(size_t o=0;o+8<=sizeof hdr && t->nobj<TOBJ;o+=8){
        uint64_t v; memcpy(&v,hdr+o,8);
        if(!is_ptr(v)) continue;
        int dup=0; for(int k=0;k<t->nobj;k++) if(t->obj[k]==(uintptr_t)v) dup=1;
        if(!dup){ t->objoff[t->nobj]=(int)o; t->obj[t->nobj++]=(uintptr_t)v; }
    }
    /* Positions-Layout schon von einer Einheit gleicher Komponenten-Klasse gelernt?
       Dann sofort locken -> Position ab dem Absetzen, auch fuer Gebaeude.      */
    try_layouts(t);
    uint64_t c70,cf0; memcpy(&c70,hdr+0x70,8); memcpy(&cf0,hdr+0xF0,8);
    t->c70=rel_libg(c70); t->cf0=rel_libg(cf0);
    t->cid=entity_card(base,t->c70,mh,t->cname,sizeof t->cname); t->cuid=g_last_uid;
    /* erster druckbarer ASCII-Lauf >=5 Zeichen als Namens-Hinweis */
    for(size_t o=0x18;o<sizeof hdr;o++){
        size_t k=0;
        while(o+k<sizeof hdr && k<sizeof(t->name)-1 &&
              (isalnum(hdr[o+k])||hdr[o+k]=='_')) k++;
        if(k>=5){ memcpy(t->name,hdr+o,k); t->name[k]=0; break; }
        o+=k;
    }
}

static Track *track_get(uintptr_t base, uint32_t hp, uint32_t mh){
    Track *fr=NULL;
    for(int i=0;i<MAXT;i++){
        if(g_tr[i].used && g_tr[i].base==base){
            /* Pool-Recycling: anderer maxHP = neue Einheit im selben Slot */
            if(g_tr[i].mh!=mh) track_init(&g_tr[i],base,mh);
            (void)hp; g_tr[i].missed=0; return &g_tr[i];
        }
        if(!g_tr[i].used && !fr) fr=&g_tr[i];
    }
    if(!fr) return NULL;
    track_init(fr,base,mh); return fr;
}

static void track_update(Track *t){
    if(t->locked){
        uint32_t r; float v;
        if(read32(t->lcomp+t->loff,&r)){ memcpy(&v,&r,4);
            if(isfinite(v)){ float dd=v-t->last; if(fabsf(dd)>0.001f) t->d=dd>0?1:-1; t->last=v; } }
        return;
    }
    if(g_nlay){ try_layouts(t); if(t->locked) return; }
    unsigned char buf[0x200];
    for(int k=0;k<t->nobj;k++){
        if(rpm(t->obj[k],buf,sizeof buf)!=(ssize_t)sizeof buf) continue;
        for(int s=0;s<TSLOT;s++){
            if(k==0 && s<6) continue;                 /* HP-Header der Entity selbst */
            float cur; memcpy(&cur,buf+s*4,4);
            float pv=t->prev[k][s]; t->prev[k][s]=cur;
            if(!t->init) continue;
            if(cur==pv) continue;   /* schneller Tick als Spiel-Logik: unveraendert = kein Abbruch */
            /* v46e: Zeitgeber/Animation (0..1, Schritte ~0.005) und Drehungen (-1..1) lockten nach dem
               Update als "Position" (29384296:+0x20, Werte 0.005..0.54, alle Einheiten "laufen" gleich).
               Position = Betrag >= 1.5, Schritt >= 0.01 je Aenderung, 6x in Folge gleiche Richtung. */
            if(!isfinite(cur) || fabsf(cur)<1.5f || cur<-5.0f || cur>400.0f || fabsf(cur-pv)<0.01f){
                t->streak[k][s]=0; continue; }
            signed char dr = cur>pv ? 1 : -1;
            if(t->dir[k][s]==dr){ if(t->streak[k][s]<200) t->streak[k][s]++; }
            else { t->streak[k][s]=1; t->dir[k][s]=dr; }
            if(t->streak[k][s]>=6){
                if(poscand_vote(t->objoff[k], s*4, t->obj[k], dr, t->base)){
                    t->locked=1; t->lcomp=t->obj[k]; t->loff=s*4; t->last=cur; t->d=dr;
                    learn_layout(t->objoff[k], s*4, t->obj[k]); return;
                }
                t->streak[k][s]=0;                    /* noch nicht bestaetigt -> weiter beobachten */
            }
        }
    }
    t->init=1;
}

/* v46h: Position direkt (versionName 17.456.261206, gemessen mit posscan 2026-12-02):
 *   Zeiger bei HP-Base-0x8 -> Objekt; +0xA0 = x, +0xA4 = y als int in Spiel-Einheiten
 *   (gemessen x 4243->4342, y 23714->23902 bei einer laufenden Truppe; +0xA8/+0xAC laufen parallel,
 *   vermutlich die vorige Position). Bestaetigt an den Tuermen: Koenige (9000,3000)/(9000,29000),
 *   Prinzessinnen (3500|14500, 6500/25500) -> Feld 18000 x 32000.                            */
#define TP_PTR_OFF  (-0x8)
#define TP_X_OFF    0xA0
#define TP_Y_OFF    0xA4
static int ent_tilepos(uintptr_t base, int32_t *x, int32_t *y){
    uint64_t p; if(!read64(base+(intptr_t)TP_PTR_OFF,&p) || !(is_ptr(p) || is_ptr_any(p))) return 0;
    int32_t v[2]; if(rpm((uintptr_t)p+TP_X_OFF,v,sizeof v)!=(ssize_t)sizeof v) return 0;   /* partial = Fehler */
    if(v[0]<-1000 || v[0]>19500 || v[1]<-1000 || v[1]>33500 || (v[0]==0 && v[1]==0)) return 0;
    *x=v[0]; *y=v[1]; return 1;
}
static void jfloat(FILE *f, float v){ if(isfinite(v)) fprintf(f,"%.4g",v); else fputs("null",f); }

/* Stale-Backoff: fand eine Stale-Neusuche dieselben Spieler-Objekte, bringt eine weitere nichts -> so lange Ruhe */
#define STALE_QUIET_MS 120000L

static void collect(const char *path, int secs, int tick_ms, int speed){
    FILE *f = strcmp(path,"-")==0 ? stdout : fopen(path,"w");
    if(!f){ fprintf(stderr,"kann '%s' nicht schreiben\n",path); return; }
    if(tick_ms<50) tick_ms=200;
    if(speed<1 || speed>8) speed=1;   /* Replay-Geschwindigkeit: t wird in Spielzeit geschrieben */
    load_regions_all();
    fprintf(stderr,"collect: suche Spieler-Objekte (%d Regionen) ...\n",g_nreg);
    long fs0=mono_ms();
    uintptr_t pl[2]={0,0}; int npl=find_both(pl);
    fprintf(stderr,"collect: Spieler-Suche fertig nach %.1f s\n",(mono_ms()-fs0)/1000.0);
    /* eigene Seite nur, wenn genau EINE Hand lesbar ist (Live-Match).
       Im Replay sind beide lesbar -> own=-1, beide Haende kommen nach "hands". */
    int own=-1, nvalid=0;
    for(int i=0;i<npl;i++){ uint32_t ids[4]; if(valid_hand(pl[i],ids)){ own=i; nvalid++; } }
    if(nvalid>1) own=-1;
    fprintf(stderr,"collect: %d Player-Objekte, lesbare Haende: %d (%s), Tick %d ms, Tempo x%d, -> %s\n",
            npl, nvalid, nvalid>1?"Replay-Modus":(own>=0?"eigenes Match":"keine"), tick_ms, speed, path);
    memset(g_tr,0,sizeof g_tr);
    g_plobj[0]=npl>0?pl[0]:0; g_plobj[1]=npl>1?pl[1]:0;
    static Ent ents_buf[512];
    int nent=scan_ents_into(ents_buf,512,0,1);
    struct timespec t0,tn; clock_gettime(CLOCK_MONOTONIC,&t0);
    long tick=0, empty=0; int rescans=0;
    uint32_t lastel[2]={99,99}; long elsame[2]={0,0};   /* Elixir steht still -> altes Objekt? */
    long stale_quiet_until=0;                           /* Stale-Pruefung bis zu dieser Zeit (ms) ausgesetzt */
    uint64_t lasth[2]={0,0}; long hsame[2]={0,0};       /* Hand steht still (v43) */
    g_int=0;
    while(!g_int){
        clock_gettime(CLOCK_MONOTONIC,&tn);
        long ms=(tn.tv_sec-t0.tv_sec)*1000L+(tn.tv_nsec-t0.tv_nsec)/1000000L;
        if(secs>0 && ms>(long)secs*1000L) break;
        tick++;
        if(tick%25==0 || nent==0){
            /* v45b: Speicherkarte neu lesen. Das Spiel legt fuer ein Match neue Regionen an;
               mit der Liste vom Start (z.B. im Menue) waeren Spieler und Einheiten darin
               unsichtbar. Direkt danach Voll-Scan -> g_hot passt wieder zu den Indizes. */
            if(tick%25==0 || tick%5==0){
                int before=g_nreg; load_regions(); load_regions_all();
                if(g_nreg-before>=20 || before-g_nreg>=20)
                    fprintf(stderr,"collect: Speicher-Regionen %d -> %d\n",before,g_nreg);
            }
            nent=scan_ents_into(ents_buf,512,0,1);
        }
        else nent=scan_ents_into(ents_buf,512,1,0);
        empty = nent ? 0 : empty+1;
        if(empty==50){ rescans=0; stale_quiet_until=0; fprintf(stderr,"collect: keine Einheiten -- Match vorbei? (sammle weiter)\n");
                       npl=find_both(pl);
                       own=-1; nvalid=0;
                       for(int i=0;i<npl;i++){ uint32_t ids[4]; if(valid_hand(pl[i],ids)){ own=i; nvalid++; } }
                       if(nvalid>1) own=-1;
                       g_plobj[0]=npl>0?pl[0]:0; g_plobj[1]=npl>1?pl[1]:0; }
        for(int i=0;i<MAXT;i++) if(g_tr[i].used) g_tr[i].missed++;
        fprintf(f,"{\"t\":%ld,\"own\":%d,\"elx\":[",ms*speed,own);
        for(int i=0;i<npl;i++){ uint32_t el; fprintf(f,i?",%d":"%d", read32(pl[i],&el)&&el<=10?(int)el:-1); }
        fputs("],\"hand\":",f);
        uint32_t ids[4];
        if(own>=0 && valid_hand(pl[own],ids)) fprintf(f,"[%u,%u,%u,%u]",ids[0],ids[1],ids[2],ids[3]);
        else fputs("null",f);
        fputs(",\"hands\":[",f);
        for(int i=0;i<npl;i++){
            if(i) fputc(',',f);
            if(valid_hand(pl[i],ids)) fprintf(f,"[%u,%u,%u,%u]",ids[0],ids[1],ids[2],ids[3]);
            else fputs("null",f);
        }
        fputc(']',f);
        fputs(",\"ents\":[",f);
        for(int i=0;i<nent;i++){
            Track *t=track_get(ents_buf[i].base,ents_buf[i].hp,ents_buf[i].mh);
            if(t) track_update(t);
            fprintf(f,"%s{\"b\":\"%lx\",\"hp\":%u,\"mh\":%u",i?",":"",
                    (unsigned long)ents_buf[i].base,ents_buf[i].hp,ents_buf[i].mh);
            if(t){
                fprintf(f,",\"c70\":%lu,\"cf0\":%lu,\"nm\":\"%s\"",
                        (unsigned long)t->c70,(unsigned long)t->cf0,t->name);
                if(t->cid) fprintf(f,",\"cid\":%u,\"cn\":\"%s\"",t->cid,t->cname);
                if(t->locked){
                    float a=NAN,b=NAN,c=NAN; uint32_t r;
                    if(t->loff>=4 && read32(t->lcomp+t->loff-4,&r)) memcpy(&a,&r,4);
                    if(read32(t->lcomp+t->loff,&r))   memcpy(&b,&r,4);
                    if(read32(t->lcomp+t->loff+4,&r)) memcpy(&c,&r,4);
                    uint64_t pc=0; read64(t->lcomp,&pc);
                    fputs(",\"pos\":[",f); jfloat(f,a); fputc(',',f); jfloat(f,b); fputc(',',f); jfloat(f,c);
                    fprintf(f,"],\"pc\":%lu,\"po\":%d,\"d\":%d",(unsigned long)rel_libg(pc),t->loff,t->d);
                    /* v46d: Fenster um die Laufkoordinate (16 Floats ab loff-0x20) -> offline finden, wo x
                       wirklich liegt (pos_check: x direkt neben y passte nicht, Abweichung wie Zufall) */
                    { float w[16]; unsigned char wb[64]; int ws=t->loff-0x20;
                      if(ws>=0 && rpm(t->lcomp+(uintptr_t)ws,wb,sizeof wb)==(ssize_t)sizeof wb){
                          memcpy(w,wb,sizeof w); fputs(",\"pw\":[",f);
                          for(int k=0;k<16;k++){ if(k) fputc(',',f); jfloat(f,w[k]); }
                          fputc(']',f);
                      } }
                }
            }
            { int32_t tx,ty;
              if(ent_tilepos(ents_buf[i].base,&tx,&ty)){
                  fprintf(f,",\"tp\":[%d,%d]",tx,ty);
                  if(t){
                      if(t->tpn && abs(ty-t->tpy)>=20){ t->tpd = ty>t->tpy ? 1 : -1; t->tpy=ty; }
                      if(!t->tpn){ t->tpy=ty; t->tpn=1; }
                      if(t->tpd) fprintf(f,",\"td\":%d",t->tpd);
                  }
              } }
            fputc('}',f);
        }
        fputs("]}\n",f); fflush(f);
        for(int i=0;i<MAXT;i++) if(g_tr[i].used && g_tr[i].missed>10) g_tr[i].used=0;
        if(tick%25==0){
            /* keine Hand lesbar = Laden oder alte Objekte vom letzten Replay -> neu suchen */
            int hv0=0; uint32_t hid0[4]; for(int i=0;i<npl;i++) if(valid_hand(pl[i],hid0)) hv0++;
            /* Ein Spieler mit Elixir dauerhaft 0 waehrend das Match laeuft ist fast sicher ein
               altes Objekt vom vorherigen Match/Replay -> dann trotz lesbarer Haende neu suchen */
            /* v43: nur alt, wenn Elixir auf 0 UND Hand unveraendert (die Trainings-KI hat immer
               Elixir 0, wechselt aber ihre Hand, wenn sie spielt -> kein altes Objekt) */
            int stale=0, stale_scan=0, npl_before=npl; uintptr_t pl_before[2]={pl[0],pl[1]};
            for(int i=0;i<npl && i<2;i++){
                uint32_t el=99; read32(pl[i],&el);
                if(el==lastel[i]) elsame[i]+=25; else { elsame[i]=0; lastel[i]=el; }
                uint32_t hh[4]; uint64_t hs=0;
                if(valid_hand(pl[i],hh)) hs=((uint64_t)hh[0]*1000003u)^((uint64_t)hh[1]*7919u)^((uint64_t)hh[2]*31u)^hh[3];
                if(hs==lasth[i]) hsame[i]+=25; else { hsame[i]=0; lasth[i]=hs; }
                /* v46j: Elixier 0 + Hand unveraendert schon nach 5 s (vorher 15 s). Ein Match startet mit 5 Elixier,
                   0 ueber 5 s bei laufenden Einheiten = altes Objekt vom letzten Match (Trainings-KI: immer 0 ->
                   findet die Neusuche dieselben Objekte, greift die 120-s-Pause wie bisher). */
                if(el==0 && elsame[i]>=25 && hsame[i]>=25 && nent>0 && ms>=stale_quiet_until) stale=1;
                /* v46i: Elixier zwischen 1 und 9 laedt im Match immer nach -> steht es 10 s still, ist das
                   Objekt alt (Match-Start: altes Spieler-Objekt mit Elixier 2 hielt den Bot 25 s blind) */
                if(el>0 && el<10 && elsame[i]>=50 && nent>0 && ms>=stale_quiet_until) stale=1;
            }
            if(stale){ hv0=0; rescans=0; stale_scan=1; elsame[0]=elsame[1]=0;
                fprintf(stderr,"collect: Elixier eines Spielers steht still -> altes Spieler-Objekt, suche neu\n"); }
            /* neu suchen: gar keine Hand, oder (begrenzt) noch nicht beide Spieler mit Hand.
               Im Live-Match bleibt es bei 1 -> nach 12 Versuchen (~1 min) Ruhe */
            /* v43: eine Neusuche haelt collect mehrere Sekunden an (Bot ist dann blind).
               Mit 1 lesbarer Hand (Live-Match, Trainings-KI meist ohne Hand) nur noch 2x
               und hoechstens alle 30 s nach dem 2. Spieler suchen. */
            if(hv0==0 || (hv0<2 && rescans<2 && (tick%150)==0)){
                rescans++;
                long rs0=mono_ms();
                uintptr_t np[2]={0,0}; int nn=find_both(np);
                long rdur=mono_ms()-rs0;
                if(rdur>2000) fprintf(stderr,"collect: Spieler-Suche im Lauf dauerte %.1f s (Ticks standen so lange)\n",rdur/1000.0);
                /* v43: Reihenfolge stabil halten -- ein Objekt, das schon da war, bleibt an seinem Platz */
                { uintptr_t o2[2]={0,0}; int used[2]={0,0};
                  for(int i=0;i<2;i++) for(int j=0;j<nn && j<2;j++)
                      if(!used[j] && np[j] && i<npl && pl[i]==np[j]){ o2[i]=np[j]; used[j]=1; }
                  for(int j=0;j<nn && j<2;j++) if(!used[j] && np[j])
                      for(int i=0;i<2;i++) if(!o2[i]){ o2[i]=np[j]; used[j]=1; break; }
                  np[0]=o2[0]; np[1]=o2[1]; nn = o2[1] ? 2 : (o2[0] ? 1 : 0); }
                if(nn!=npl || np[0]!=pl[0] || (nn>1 && np[1]!=pl[1])){
                    npl=nn; pl[0]=np[0]; pl[1]=np[1];
                    lastel[0]=lastel[1]=99; elsame[0]=elsame[1]=0; hsame[0]=hsame[1]=0;
                    own=-1; nvalid=0;
                    for(int i=0;i<npl;i++){ uint32_t ids2[4]; if(valid_hand(pl[i],ids2)){ own=i; nvalid++; } }
                    if(nvalid>1) own=-1;
                    g_plobj[0]=npl>0?pl[0]:0; g_plobj[1]=npl>1?pl[1]:0;
                    fprintf(stderr,"collect: Spieler-Objekte neu gesucht -> %d, lesbare Haende %d\n",npl,nvalid);
                }
                if(stale_scan){      /* diese Neusuche kam von der Stale-Pruefung */
                    int same = (npl==npl_before && pl[0]==pl_before[0] && pl[1]==pl_before[1]);
                    stale_quiet_until = same ? ms + STALE_QUIET_MS : 0;
                    if(same) fprintf(stderr,"collect: Neusuche fand dieselben Spieler-Objekte -> Stale-Pruefung %ld s ausgesetzt\n",STALE_QUIET_MS/1000);
                }
            }
            int lk=0, kc=0; for(int i=0;i<MAXT;i++) if(g_tr[i].used){ if(g_tr[i].locked) lk++; if(g_tr[i].cid) kc++; }
            int hv=0; uint32_t hid[4]; for(int i=0;i<npl;i++) if(valid_hand(pl[i],hid)) hv++;
            int hnew=0; for(int i=0;i<npl;i++){ uint32_t t4[4]; if(hand_new(pl[i],t4)) hnew++; }
            fprintf(stderr,"collect: t=%lds  Tick=%ldms(Soll %d)  Einheiten=%d  Position gelernt=%d  Karte erkannt=%d  Haende lesbar=%d/%d (neuer Weg %d)  Elixir=",
                    ms/1000, tick?ms/tick:0, tick_ms, nent,lk,kc,hv,npl,hnew);
            for(int i=0;i<npl;i++){ uint32_t el=0; read32(pl[i],&el); fprintf(stderr,i?",%u":"%u",el); }
            fputc('\n',stderr);
        }
        clock_gettime(CLOCK_MONOTONIC,&tn);
        long el=(tn.tv_sec-t0.tv_sec)*1000L+(tn.tv_nsec-t0.tv_nsec)/1000000L-ms;
        if(el<tick_ms) usleep((useconds_t)(tick_ms-el)*1000);
    }
    g_int=0;
    if(f!=stdout) fclose(f);
    fprintf(stderr,"collect beendet (%ld Ticks)\n",tick);
}


/* v44: dumplib <datei>  --  libg.so so wie sie ENTSCHLUESSELT im Speicher liegt, als ein Stueck
   ab der Lib-Base (Luecken/unlesbare Seiten = 0). Dazu die direkt anschliessende .bss.
   Fuer Ghidra: "Raw Binary", AARCH64:LE:64:v8A, Base Address = ausgegebene Base. */
static void dumplib_cmd(const char *out){
    char path[64]; snprintf(path,sizeof path,"/proc/%d/maps",g_pid);
    FILE *f=fopen(path,"r"); if(!f){ printf("maps nicht lesbar\n"); return; }
    uintptr_t st[256], en[256]; char pm[256][8]; int n=0, after=0;
    char line[512];
    while(fgets(line,sizeof line,f) && n<256){
        unsigned long s,e; char perms[8]={0}; char rest[400]={0};
        int nf=sscanf(line,"%lx-%lx %7s %*s %*s %*s %399[^\n]",&s,&e,perms,rest);
        if(nf<3) continue;
        if(nf<4) rest[0]=0;
        int is_lib = strstr(rest,"libg.so")!=NULL;
        int is_bss = after && (rest[0]==0 || strstr(rest,"[anon:.bss]")) && n>0 && (uintptr_t)s==en[n-1];
        if(is_lib || is_bss){ st[n]=s; en[n]=e; strncpy(pm[n],perms,7); pm[n][7]=0; n++; after=1; }
        else if(after && !is_lib) after=0;
    }
    fclose(f);
    if(!n){ printf("libg.so nicht in maps\n"); return; }
    uintptr_t base=st[0], end=en[n-1];
    for(int i=0;i<n;i++){ if(st[i]<base) base=st[i]; if(en[i]>end) end=en[i]; }
    FILE *o=fopen(out,"wb"); if(!o){ printf("kann %s nicht schreiben\n",out); return; }
    static unsigned char buf[65536], zero[65536];
    size_t total=0, bad=0;
    for(uintptr_t a=base; a<end; a+=sizeof buf){
        size_t len = (end-a) < sizeof buf ? (size_t)(end-a) : sizeof buf;
        int inmap=0; for(int i=0;i<n;i++) if(a<en[i] && a+len>st[i]) inmap=1;
        ssize_t r = inmap ? rpm(a,buf,len) : -1;
        if(r==(ssize_t)len) fwrite(buf,1,len,o);
        else {                                   /* seitenweise nachlesen, Rest 0 */
            for(size_t k=0;k<len;k+=4096){
                size_t l2 = (len-k)<4096 ? len-k : 4096;
                if(inmap && rpm(a+k,buf,l2)==(ssize_t)l2) fwrite(buf,1,l2,o);
                else { fwrite(zero,1,l2,o); bad+=l2; }
            }
        }
        total+=len;
    }
    fclose(o);
    printf("libg Dump -> %s\n  Base 0x%lx  Groesse %zu Bytes (%zu unlesbar = 0)\n", out,(unsigned long)base,total,bad);
    for(int i=0;i<n;i++)
        printf("  Segment +0x%lx .. +0x%lx  %s\n",(unsigned long)(st[i]-base),(unsigned long)(en[i]-base),pm[i]);
    printf("Ghidra: Raw Binary, Language AARCH64:LE:64:v8A, Base Address 0x%lx\n",(unsigned long)base);
}


/* v44: towerinfo -- wem gehoeren die Tuerme? Sucht in jedem Turm-Objekt (die 6 Einheiten mit den
   meisten Max-HP) nach Zeigern auf die beiden Spieler-Objekte und nach Feldern, die die Tuerme
   sauber 3 + 3 aufteilen (moegliches Team-Feld). Ausgabe zum Auswerten, aendert nichts. */
static void towerinfo_cmd(void){
    uintptr_t pl[2]={0,0}; int npl=find_both(pl);
    static Ent eb[512]; int ne=scan_ents_into(eb,512,0,1);
    Ent tw[6]; int nt=0;
    for(int k=0;k<6;k++){                       /* 6 groesste Max-HP */
        int best=-1;
        for(int i=0;i<ne;i++){
            if(eb[i].mh<1000) continue;
            int used=0; for(int j=0;j<nt;j++) if(tw[j].base==eb[i].base) used=1;
            if(used) continue;
            if(best<0 || eb[i].mh>eb[best].mh) best=i;
        }
        if(best<0) break;
        tw[nt++]=eb[best];
    }
    printf("Spieler-Objekte: %d  [0]=0x%lx  [1]=0x%lx\n", npl,(unsigned long)pl[0],(unsigned long)pl[1]);
    for(int j=0;j<nt;j++) printf("Turm %d: 0x%lx  HP %u/%u\n", j,(unsigned long)tw[j].base,tw[j].hp,tw[j].mh);
    if(nt<6){ printf("weniger als 6 Tuerme gefunden -- im laufenden Match ausfuehren\n"); return; }
    enum { SZ = 0x800 };
    static unsigned char m[6][SZ];
    for(int j=0;j<6;j++) if(rpm(tw[j].base,m[j],SZ)!=SZ) memset(m[j],0,SZ);
    /* 1) Zeiger auf Spieler-Objekte */
    for(int j=0;j<6;j++) for(int o=0;o+8<=SZ;o+=8){
        uint64_t v; memcpy(&v,m[j]+o,8);
        for(int q=0;q<2;q++) if(pl[q] && v==pl[q])
            printf("  Turm %d +0x%03x -> Spieler-Objekt [%d]\n", j,o,q);
    }
    /* 2) Felder (4 Byte), die genau 2 Werte haben und 3 + 3 aufteilen */
    int shown=0;
    for(int o=0;o+4<=SZ && shown<40;o+=4){
        uint32_t v[6]; for(int j=0;j<6;j++) memcpy(&v[j],m[j]+o,4);
        uint32_t a=v[0], b=0; int na=0, nb=0, ok=1, hasb=0;
        for(int j=0;j<6;j++){ if(v[j]==a) na++; else if(!hasb){ b=v[j]; hasb=1; nb++; } else if(v[j]==b) nb++; else ok=0; }
        if(ok && hasb && na==3 && nb==3){
            printf("  Feld +0x%03x teilt 3+3: ", o);
            for(int j=0;j<6;j++) printf("%s%u", j?",":"", v[j]);
            printf("\n"); shown++;
        }
    }
}


/* v44b: towerscan -- sucht ein Seiten-/Team-Feld der Tuerme. Erwartete Aufteilung kommt aus den
   Max-HP: der hoehere Koenig gehoert zu den hoeheren Prinzessinnen (eigene Seite = Gruppe A).
   Sucht direkt im Turm-Objekt (1/4 Byte) und eine Zeiger-Ebene tiefer (4 Byte). */
static int grp_ok(const uint32_t *v, const int *g){
    uint32_t a=0,b=0; int ha=0,hb=0;
    for(int j=0;j<6;j++){
        if(g[j]==0){ if(!ha){a=v[j];ha=1;} else if(v[j]!=a) return 0; }
        else       { if(!hb){b=v[j];hb=1;} else if(v[j]!=b) return 0; }
    }
    return ha && hb && a!=b;
}
static void towerscan_cmd(void){
    static Ent eb[512]; int ne=scan_ents_into(eb,512,0,1);
    Ent tw[6]; int nt=0;
    for(int k=0;k<6;k++){
        int best=-1;
        for(int i=0;i<ne;i++){
            if(eb[i].mh<1000) continue;
            int used=0; for(int j=0;j<nt;j++) if(tw[j].base==eb[i].base) used=1;
            if(used) continue;
            if(best<0 || eb[i].mh>eb[best].mh) best=i;
        }
        if(best<0) break;
        tw[nt++]=eb[best];
    }
    if(nt<6){ printf("weniger als 6 Tuerme -- im laufenden Match ausfuehren\n"); return; }
    /* Gruppen: 2 Koenige = 2 groesste Max-HP; Prinzessinnen-Paare = gleiche Max-HP */
    int g[6]; uint32_t kA = tw[0].mh>tw[1].mh?tw[0].mh:tw[1].mh;   /* tw ist nach mh sortiert */
    uint32_t pmax=0; for(int j=2;j<6;j++) if(tw[j].mh>pmax) pmax=tw[j].mh;
    for(int j=0;j<6;j++) g[j] = (j<2) ? (tw[j].mh==kA?0:1) : (tw[j].mh==pmax?0:1);
    int na=0; for(int j=0;j<6;j++) na+=(g[j]==0);
    printf("Gruppe A (hoeheres Level): "); for(int j=0;j<6;j++) if(g[j]==0) printf("%u ",tw[j].mh); printf("\n");
    if(na!=3){ printf("Max-HP trennen die Seiten nicht eindeutig (gleiches Level?) -- abgebrochen\n"); return; }
    enum { SZ=0x800, SZ2=0x400 };
    static unsigned char m[6][SZ], m2[6][SZ2];
    for(int j=0;j<6;j++) if(rpm(tw[j].base,m[j],SZ)!=SZ) memset(m[j],0,SZ);
    int hits=0;
    for(int o=0;o<SZ && hits<60;o++){                 /* 1 Byte */
        uint32_t v[6]; for(int j=0;j<6;j++) v[j]=m[j][o];
        if(grp_ok(v,g)){ int ia=-1,ib=-1; for(int j=0;j<6;j++){ if(g[j]==0&&ia<0)ia=j; if(g[j]==1&&ib<0)ib=j; }
            printf("  +0x%03x (1 Byte): A=%u  B=%u\n",o,v[ia],v[ib]); hits++; }
    }
    for(int o=0;o+4<=SZ && hits<60;o+=4){             /* 4 Byte */
        uint32_t v[6]; for(int j=0;j<6;j++) memcpy(&v[j],m[j]+o,4);
        if(grp_ok(v,g)){ int ia=-1,ib=-1; for(int j=0;j<6;j++){ if(g[j]==0&&ia<0)ia=j; if(g[j]==1&&ib<0)ib=j; }
            printf("  +0x%03x (4 Byte): A=%u (0x%x)  B=%u (0x%x)\n",o,v[ia],v[ia],v[ib],v[ib]); hits++; }
    }
    for(int o=0;o+8<=SZ && hits<80;o+=8){             /* eine Zeiger-Ebene tiefer */
        uint64_t p[6]; int allp=1;
        for(int j=0;j<6;j++){ memcpy(&p[j],m[j]+o,8); if(!is_ptr(p[j])) allp=0; }
        if(!allp) continue;
        int okr=1; for(int j=0;j<6;j++) if(rpm((uintptr_t)p[j],m2[j],SZ2)!=SZ2) okr=0;
        if(!okr) continue;
        for(int o2=0;o2+4<=SZ2 && hits<80;o2+=4){
            uint32_t v[6]; for(int j=0;j<6;j++) memcpy(&v[j],m2[j]+o2,4);
            if(grp_ok(v,g)){ int ia=-1,ib=-1; for(int j=0;j<6;j++){ if(g[j]==0&&ia<0)ia=j; if(g[j]==1&&ib<0)ib=j; }
                printf("  +0x%03x -> +0x%03x: A=%u (0x%x)  B=%u (0x%x)\n",o,o2,v[ia],v[ia],v[ib],v[ib]); hits++; }
        }
    }
    if(!hits) printf("kein Feld gefunden, das die Seiten trennt\n");
}


/* v44c: teams -- Byte an +0x7f8 (Kandidat Team-Feld) fuer ALLE Einheiten anzeigen */
static void teams_cmd(void){
    static Ent eb[512]; int ne=scan_ents_into(eb,512,0,1);
    int cnt[3]={0,0,0};
    for(int i=0;i<ne;i++){
        unsigned char b=0xff; int ok = rpm(eb[i].base+0x7f8,&b,1)==1;
        printf("  0x%lx  HP %5u/%5u  +0x7f8=%s%u\n",(unsigned long)eb[i].base,eb[i].hp,eb[i].mh, ok?"":"? ", ok?b:0);
        if(ok && b<=1) cnt[b]++; else cnt[2]++;
    }
    printf("Team 0: %d  Team 1: %d  anderes/unlesbar: %d\n",cnt[0],cnt[1],cnt[2]);
}

/* ===================================================================== */
static int run_cmd(char *p){
    while(*p==' '||*p=='\t') p++;
    if(!*p) return 0;
    if(strncmp(p,"hand",4)==0 && (p[4]==' '||p[4]==0)){
        char *h=p+4; while(*h==' ') h++;
        hand((uintptr_t)strtoull(h,NULL,16)); return 0;
    }
    if(strncmp(p,"unitpath",8)==0){
        char *h=p+8; while(*h==' ') h++;
        char *e; uintptr_t b=(uintptr_t)strtoull(h,&e,16); uint32_t id=(uint32_t)strtoul(e,NULL,10);
        if(!b) printf("Nutzung: unitpath <base> [karten-id]   ohne ID: alle Karten-IDs/-Namen\n");
        else unitpath_cmd(b,id);                       /* id 0 = jede Karte */
        return 0;
    }
    if(strncmp(p,"cardof",6)==0){
        char *h=p+6; while(*h==' ') h++;
        cardof_cmd((uintptr_t)strtoull(h,NULL,16)); return 0;
    }
    if(strncmp(p,"card",4)==0){
        char *h=p+4; while(*h==' ') h++;
        uint32_t id=(uint32_t)strtoul(h,NULL,10);
        const CardInfo *c=card_lookup(id);
        if(c) printf("  id=%u : %s  cost=%d  (%s)\n", id, c->name, c->cost, c->rarity);
        else  printf("  id=%u : unbekannt\n", id);
        return 0;
    }
    if(strncmp(p,"collect",7)==0){
        char *h=p+7; while(*h==' ') h++;
        char path[256]="-"; int secs=0, tms=200;
        int spd=1;
        if(*h) sscanf(h,"%255s %d %d %d",path,&secs,&tms,&spd);
        collect(path,secs,tms,spd); return 0;
    }
    if(strncmp(p,"players",7)==0){ players_cmd(); return 0; }
    if(strncmp(p,"plscan",6)==0){ plscan_cmd(); return 0; }
    if(strncmp(p,"plref",5)==0){ plref_cmd(); return 0; }
    if(strncmp(p,"handscan",8)==0){ int sec=40; sscanf(p+8,"%d",&sec); handscan_cmd(sec); return 0; }   /* vor "hands"! */
    if(strncmp(p,"hands",5)==0){ hands_cmd(); return 0; }
    if(strncmp(p,"pathto",6)==0){
        uintptr_t t=(uintptr_t)strtoull(p+6,NULL,16); uintptr_t pl[2]={0,0}; int npl=find_both(pl);
        long ch[8]; int cl=0,cp=-1;
        printf("Pfad-Suche zu 0x%lx von %d Spieler(n) ...\n",(unsigned long)t,npl);
        if(!pathto_run(t,pl,npl,4,1,ch,&cl,&cp)) printf("kein Pfad in 4 Ebenen\n");
        return 0;
    }
    if(strncmp(p,"handfind",8)==0){ int sec=60; sscanf(p+8,"%d",&sec); handfind_cmd(sec); return 0; }
    if(strncmp(p,"handwatch",9)==0){ int sec=40; sscanf(p+9,"%d",&sec); handwatch_cmd(sec); return 0; }
    if(strncmp(p,"towerinfo",9)==0){ towerinfo_cmd(); return 0; }
    if(strncmp(p,"towerscan",9)==0){ towerscan_cmd(); return 0; }
    if(strncmp(p,"teams",5)==0){ teams_cmd(); return 0; }
    if(strncmp(p,"dumplib",7)==0){
        char *o=p+7; while(*o==' ') o++;
        dumplib_cmd(*o?o:"/data/local/tmp/libg_dump.bin"); return 0;
    }
    if(strncmp(p,"ents",4)==0){ ents(); return 0; }
    if(strncmp(p,"bot",3)==0){ bot(); return 0; }
    if(strncmp(p,"savefile",8)==0){
        char *h=p+8; while(*h==' ')h++;
        char *e1=h,*e2;
        uintptr_t s=(uintptr_t)strtoull(h,&e1,16);
        uintptr_t en=(uintptr_t)strtoull(e1,&e2,16);
        while(*e2==' ')e2++;
        if(!*e2) printf("Nutzung: savefile <start> <end> <pfad>\n");
        else savefile(s,en,e2);
        return 0;
    }
    if(strncmp(p,"posscan",7)==0){
        char *h=p+7; while(*h==' ') h++;
        char *e; uintptr_t b=(uintptr_t)strtoull(h,&e,16); int sec=10; sscanf(e,"%d",&sec);
        load_regions(); load_regions_all();
        if(!b) printf("Nutzung: posscan <base> [sekunden]\n"); else posscan_cmd(b,sec);
        return 0;
    }
    if(strncmp(p,"findpos",7)==0){
        char *h=p+7; while(*h==' ') h++;
        findpos((uintptr_t)strtoull(h,NULL,16)); return 0;
    }
    if(strncmp(p,"track",5)==0){
        char *h=p+5; while(*h==' ') h++;
        track((uintptr_t)strtoull(h,NULL,16)); return 0;
    }
    char cmd=*p;
    char *arg=p+1; while(*arg==' '||*arg=='\t') arg++;
    switch(cmd){
        case 'i': scan_int((uint32_t)strtoll(arg,NULL,0)); break;
        case 'f': scan_float(strtof(arg,NULL)); break;
        case 'R': { char *q2; float lo=strtof(arg,&q2); float hi=strtof(q2,NULL); scan_range(lo,hi); } break;
        case 'n': narrow(arg); break;
        case '>': filter_cmp('>'); break;
        case '<': filter_cmp('<'); break;
        case '=': filter_cmp('='); break;
        case 'c': filter_cmp('c'); break;
        case 'g':
            if(!*arg){ g_scan_lo=g_scan_hi=0; printf("Scan-Bereich: alles\n"); }
            else { char *q2; g_scan_lo=(uintptr_t)strtoull(arg,&q2,16); g_scan_hi=(uintptr_t)strtoull(q2,NULL,16);
                   printf("Scan-Bereich: 0x%lx - 0x%lx\n",(unsigned long)g_scan_lo,(unsigned long)g_scan_hi); }
            break;
        case 'd': { char *pl=strchr(arg,'+'); uintptr_t b=(uintptr_t)strtoull(arg,NULL,16);
                    if(pl) b += (uintptr_t)strtoull(pl+1,NULL,16);
                    dump(b); } break;
        case 'x': find_ptr((uintptr_t)strtoull(arg,NULL,16)); break;
        case 's': scan_str(arg); break;
        case 'l': list(); break;
        case 'r': { uintptr_t a=(uintptr_t)strtoull(arg,NULL,16); uint64_t v;
                    if(read64(a,&v)){ uint32_t lo=(uint32_t)v; float f; memcpy(&f,&lo,4);
                        printf("  0x%lx  i=%d  f=%g\n",(unsigned long)a,(int32_t)lo,f); }
                    else printf("  unlesbar\n"); } break;
        case 'w': watch((uintptr_t)strtoull(arg,NULL,16)); break;
        case 'p': printf("pid=%d  Regionen=%d  Bereich=%s\n", g_pid, g_nreg, g_scan_hi?"gesetzt":"alles"); break;
        case 'q': return 1;
        default: printf("unbekannt: %c\n", cmd);
    }
    return 0;
}

int main(int argc, char **argv){
    const char *target = argc>1 ? argv[1] : "com.supercell.clashroyale";
    g_pid = find_pid(target);
    if(!g_pid){ fprintf(stderr,"Prozess '%s' nicht gefunden (als root starten?)\n", target); return 1; }
    load_regions();
    uintptr_t lb=libg_base();
    g_libg=lb;
    if(lb){ g_pos_vtable=lb+VTABLE_OFF;
            fprintf(stderr,"libg-Base=0x%lx  pos-vtable=0x%lx\n",(unsigned long)lb,(unsigned long)g_pos_vtable); }
    else fprintf(stderr,"libg.so nicht in maps gefunden -- Position/Player deaktiviert\n");
    fprintf(stderr,"pid=%d  Regionen=%d  Ziel=%s\n", g_pid, g_nreg, target);
    signal(SIGINT, on_int);
    signal(SIGSEGV, on_crash); signal(SIGBUS, on_crash); signal(SIGABRT, on_crash); signal(SIGFPE, on_crash);
    setvbuf(stdout, NULL, _IOLBF, 0);   /* v45d: zeilenweise -> bei Absturz/Strg+C bleibt das Bisherige sichtbar */

    /* Einmal-Modus: crmem <pkg> <befehl ...>  (fuer adb-Streaming) */
    if(argc>2){
        char line[512]={0};
        for(int i=2;i<argc;i++){ strncat(line,argv[i],sizeof line-strlen(line)-2); strcat(line," "); }
        run_cmd(line);
        free(g_cand); return 0;
    }

    printf("Befehle: i f R n  > < = c  g d x s l r w  hand card ents players handscan unitpath posscan collect findpos track bot p q\n");
    char line[512];
    for(;;){
        printf("> "); fflush(stdout);
        if(!fgets(line, sizeof line, stdin)){
            if(g_int){ g_int=0; printf("\n"); continue; }
            break;
        }
        size_t ln=strlen(line); while(ln && (line[ln-1]=='\n'||line[ln-1]=='\r')) line[--ln]=0;
        if(run_cmd(line)) break;
    }
    free(g_cand);
    return 0;
}