#!/usr/bin/env python3.11
"""looks.py (FB-22): seeded creature LOOK records + live condition tells -> narration hints.
look = {silhouette, traits[2-3], move, gear}, drawn ONCE per creature from a private seeded roller (never the game dice) and stored on the combatant.
condition_tell is derived live from HP band + mood. Hints are facts for the narrator to weave in; never a list in chat."""
import dice, appearance

_GENERIC = {"silhouette": ["a figure", "a shape"], "traits": ["scuffed knuckles", "a watchful squint", "dirt-streaked skin", "a crooked posture"],
            "move": ["moves with care", "shifts its weight"], "gear": ["worn kit"]}
_HOOD = ["hood hiding the face", "hood low over the eyes", "cowl shadowing the brow"]
T = {
    "cultist": {"silhouette": ["a lean hooded figure", "a stooped robed figure", "a broad-shouldered hooded figure"],
                "traits": ["pale chin and cracked lips", "ink-stained fingers", "a tattoo on the wrist", "hollow cheeks", "a nervous twitch", "a ritual cord at the throat", "bitten nails"],
                "move": ["shuffles like a sleepwalker", "steps in rehearsed little paces", "sways as if listening to music"], "gear": ["a plain robe and a curved dagger", "a robe patched with grave-dirt", "a robe and a bone-handled knife"]},
    "cultist fanatic": {"silhouette": ["a gaunt hooded figure", "a tall robed figure with a stiff spine"],
                        "traits": ["feverish bright eyes", "a shaved scalp with scar-lines", "a dried-blood smear on the brow", "cracked, murmuring lips", "veins standing at the temples"],
                        "move": ["advances in jerks, mouth still chanting", "prowls with a hunter's patience", "lurches forward with zeal"], "gear": ["a dark robe with a bone amulet", "a robe stitched with pale thread and a ritual blade"]},
    "priest": {"silhouette": ["a heavy-set robed figure", "a thin, composed figure in layered vestments"],
               "traits": ["a silver holy symbol worn smooth", "calm, unblinking eyes", "ash on the forehead", "a soft, steady voice", "beads wound round one fist"],
               "move": ["glides without hurry", "plants each foot as if on an altar step"], "gear": ["layered vestments and a heavy mace", "a stained stole and a bronze symbol"]},
    "bandit": {"silhouette": ["a wiry man in mismatched leathers", "a stocky ruffian", "a rangy, sun-browned figure"],
               "traits": ["a broken nose", "a missing front tooth", "a neck scar", "a sunburned scalp", "a patchy beard", "a ragged ear", "a grin full of bad teeth"],
               "move": ["rolls his shoulders as he comes", "hops from foot to foot", "swaggers in close"], "gear": ["a notched scimitar and a patched jerkin", "a light crossbow and a studded vest"]},
    "bandit captain": {"silhouette": ["a broad, scarred leader in good boots", "a tall figure with a plumed, battered hat"],
                       "traits": ["a lip-splitting scar", "ringed fingers", "a stolen officer's cloak", "one gold tooth", "hard grey eyes"],
                       "move": ["strides with command", "circles with a duelist's footwork"], "gear": ["a well-kept blade and a dagger at the belt", "a studded coat and a ringed sword-hand"]},
    "scout": {"silhouette": ["a lean figure in muted greens", "a quick, light-boned figure"],
              "traits": ["a weathered, windburnt face", "mud-smeared cheeks", "keen, flicking eyes", "a feather in the hat band", "a braid tucked under the hood"],
              "move": ["flits from cover to cover", "keeps low and quiet", "bounds light on the balls of the feet"], "gear": ["a shortbow and a quiver of fletched arrows", "a hooded cloak and a short sword"]},
    "ghoul": {"silhouette": ["a gaunt, hunched shape", "a long-limbed, stooped horror"],
              "traits": ["grey skin stretched over ribs", "a jaw hanging too wide", "yellow claws caked in dirt", "milky, sunken eyes", "black gums and splintered teeth", "dribbling drool"],
              "move": ["scuttles low on knuckles", "lopes with a loose, wrong gait", "twitches and darts"], "gear": ["tattered burial rags"]},
    "ghoul-thrall": {"silhouette": ["a gaunt, stooped shape in rotted finery"],
                     "traits": ["grey skin like wet paper", "claws chipped to stubs", "a jaw wired shut with grave-cord", "milky eyes that follow warmth"],
                     "move": ["shambles in a loose, hungry lope", "drags one foot"], "gear": ["a rotted shroud"]},
    "wight": {"silhouette": ["a tall armored corpse", "a stately, hollow-eyed figure"],
              "traits": ["eyes like cold coals", "skin like old parchment", "frost on the lips", "a rusted circlet"],
              "move": ["marches without sound", "turns its head before its body"], "gear": ["tarnished mail and a notched longsword"]},
    "ogre": {"silhouette": ["a hulking, pot-bellied brute", "a towering slab of a man-thing"],
             "traits": ["a heavy, sloping brow", "fists like anvils", "a hide kilt and flies", "a bellowing, gap-toothed mouth"],
             "move": ["stomps and the ground shivers", "lumbers with swinging arms"], "gear": ["a tree-trunk club"]},
    "zombie": {"silhouette": ["a swaying, rotting shape"], "traits": ["flesh sloughing off", "a slack jaw", "clouded eyes", "a missing hand"],
               "move": ["staggers with arms out", "drags itself forward"], "gear": ["burial rags"]},
    "lean highland wolf": {"silhouette": ["a rangy grey wolf"], "traits": ["ribs showing", "a torn ear", "yellow, hungry eyes", "matted fur"],
                           "move": ["pads low and circling", "stalks with its head down"], "gear": ["a patchy coat"]},
    "barrow revenant": {"silhouette": ["a tall shrouded dead warrior"], "traits": ["empty helm and green fire in the eyes", "grave-moss on the armor", "bones showing at the wrists"],
                        "move": ["advances implacably", "heaves its blade up in slow arcs"], "gear": ["corroded plate and a barrow-sword"]},
    "sarcophagus aspirant": {"silhouette": ["a stiff figure in grave-wrap"], "traits": ["dust trailing from the wrappings", "a gold-flecked mask", "cracked, papery hands"],
                             "move": ["steps stiffly like a statue waking"], "gear": ["linen wraps and a curved bronze blade"]},
    "wrapped aspirant": {"silhouette": ["a figure bound head to toe in old linen"], "traits": ["dust shedding from the wraps", "dark eyes glinting between folds", "a hand that twitches"],
                         "move": ["shuffles with pent-up energy"], "gear": ["linen wraps and a rusted blade"]},
    "hall specter": {"silhouette": ["a wavering, translucent shape"], "traits": ["a face that keeps slipping", "a cold fog at the feet", "hollow wailing mouth"],
                     "move": ["drifts through the air", "flickers from spot to spot"], "gear": ["the ghost of a nobleman's robe"]},
    "rival scout": {"silhouette": ["a lean figure in muted travel gear"], "traits": ["a close-cropped scalp", "mud-spattered boots", "an alert, measuring stare", "a sly half-smile"],
                    "move": ["moves in quick silent steps"], "gear": ["a shortbow and a hooded cloak"]},
    "narbossa": {"silhouette": ["a regal, sharp-boned figure"], "traits": ["a cold, appraising stare", "a veil of silver hair", "rings on every finger"],
                 "move": ["glides with deliberate poise"], "gear": ["dark finery and a slim staff"]},
    "ostrava kelm": {"silhouette": ["a heavy, grizzled figure"], "traits": ["a scarred, sun-cracked face", "a grey-streaked beard", "one clouded eye"],
                     "move": ["plants himself like a wall"], "gear": ["battered plate and a notched axe"]},
    "cracked velsharoon statue": {"silhouette": ["a towering stone figure"], "traits": ["a crack running across the face", "green light seeping from the seams", "a skull-fingered hand"],
                                  "move": ["grinds when it turns"], "gear": ["a stone staff"]},
    # PCs: sheet-note derived, fixed
    "pc:sample_a": {"silhouette": ["a small fairy barbarian"], "traits": ["a soft pink glow about the skin", "wild hair and bared teeth", "gossamer wings buzzing"],
                   "move": ["hovers low and spring-loaded"], "gear": ["a greatsword nearly as big as he is"], "fixed": True},
    "pc:sample_c": {"silhouette": ["an owlin monk"], "traits": ["a cracked plague-doctor mask", "ruffled feathers", "round, unblinking eyes behind the mask"],
                   "move": ["glides on near-silent feet"], "gear": ["wrapped hands and a pale monk's sash"], "fixed": True},
}
MOOD_TELL = {"PANIC": "shaking", "COWARD": "flinching", "WARY": "watchful", "AGGRESSIVE": "grinning", "FANATIC": "wild-eyed"}


def _key(c):
    n = (c.get("monster_key") or c.get("name") or "").lower().strip()
    if c.get("side") == "party" or c.get("kind") == "pc":
        for k in ("sample_a", "sample_c"):
            if k in (c.get("id", "") + c.get("name", "")).lower():
                return "pc:" + k
        return None
    while n and n[-1].isdigit():
        n = n[:-1].strip(" _#")
    if n not in T:
        n = n.replace("_", " ")
    return n if n in T else next((k for k in T if not k.startswith("pc:") and k in n), None)


def _seed(c):
    try:
        return appearance.seed_for(c["id"], "look")
    except Exception:
        return appearance.seed_for(c["id"], "look", campaign_seed="fb22")


def draw(c):
    t = T.get(_key(c), _GENERIC)
    if t.get("fixed"):
        return {"silhouette": t["silhouette"][0], "traits": list(t["traits"][:3]), "move": t["move"][0], "gear": t["gear"][0]}
    r = dice.Roller(seed=_seed(c), log_enabled=False)
    pick = lambda xs: xs[int(r.uniform() * len(xs))]
    sil = pick(t["silhouette"])
    pool, traits = list(t["traits"]), []
    for _ in range(2 + (1 if r.uniform() < 0.5 else 0)):
        if pool:
            traits.append(pool.pop(int(r.uniform() * len(pool))))
    if _key(c) in ("cultist", "cultist fanatic", "priest") and r.uniform() < 0.5:
        traits.insert(0, pick(_HOOD))
    return {"silhouette": sil, "traits": traits[:3], "move": pick(t["move"]), "gear": pick(t["gear"])}


def ensure(c):
    """Attach the look ONCE (never re-rolled)."""
    if not c.get("look"):
        c["look"] = draw(c)
    return c


def condition_tell(c):
    if c.get("dead") or c.get("hp", 1) <= 0:
        return "down" if not c.get("dead") else None
    mx = max(1, c.get("max_hp", 1))
    f = c["hp"] / mx
    bits = []
    if f <= 0.25:
        bits.append("barely standing")
    elif f <= 0.5:
        bits.append("bloodied")
    m = ((c.get("mood") or {}).get("current") or "").upper()
    if m in MOOD_TELL and c.get("side") != "party":
        bits.append(MOOD_TELL[m])
    return ", ".join(bits) or None


def hints_for(c, rotate=0):
    """1-2 short hints for one creature."""
    lk = c.get("look") or draw(c)
    name = c.get("name", "it")
    pool = [lk["silhouette"] + ", " + lk["traits"][0], f"{lk['move']}", f"{lk['gear']}"] + [t for t in lk["traits"][1:]]
    h = [f"{name}: {pool[rotate % len(pool)]}"]
    ct = condition_tell(c)
    if ct:
        h.append(f"{name}: {ct}")
    elif len(pool) > 1:
        h.append(f"{name}: {pool[(rotate + 1) % len(pool)]}")
    return h[:2]


ID_KEYS = ("attacker", "target", "who", "by", "actor", "caster", "mover")


def narration_hints(enc, raw_facts, dm=False):
    ids = []
    for f in raw_facts:
        if isinstance(f, dict):
            for k in ID_KEYS:
                v = f.get(k)
                if isinstance(v, str) and v in enc["combatants"] and v not in ids:
                    ids.append(v)
            for v in f.get("targets") or []:
                v = v if isinstance(v, str) else (v or {}).get("id")
                if v in enc["combatants"] and v not in ids:
                    ids.append(v)
    out = []
    for i in ids[:3]:
        c = enc["combatants"][i]
        if c.get("fled") or (c.get("hidden_form") and not dm):
            continue
        out += hints_for(c, rotate=enc.get("round", 0) + len(out))
    return out
